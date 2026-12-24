"""Keep one agent turn inside the context window: trim, compact, or stop (CMP-1, CMP-10).

The check runs before every model call in the tool loop. Stage 1 elides older tool results of
this turn by rule. Stage 2 folds the conversation before this turn into one summary. Stage 3
stops the turn with a message the user and the model both read. See docs/direction/compact.md.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass

from cli.chat_events import events_of
from integrations.shell.runner import truncate_output

# Elided results are cut with the shell's head/tail rule (integrations.shell.runner); the marker
# names this path so the model knows the rest is gone and can be fetched by running the tool again.
TRIM_LIMIT_CHARS = 1200
ELIDED_MARK = "re-run the tool to see it"

Summarize = Callable[[list[dict[str, object]]], str | None]
Say = Callable[[str], None]


@dataclass(frozen=True)
class TurnBudget:
    """The window of the model in use, the reply reserve, and the compaction for this turn."""

    context_length: int
    reserve: int
    summarize: Summarize | None = None

    @property
    def limit(self) -> int:
        """Tokens the request may take: the window minus what the reply may use."""
        return max(self.context_length - self.reserve, 1)


@dataclass(frozen=True)
class Fit:
    """The messages to send, and the overflow message when the turn must stop instead."""

    messages: list[dict[str, object]]
    overflow: str | None = None


def _text_of(content: object) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(
            str(block.get("text") or "")
            for block in content
            if isinstance(block, dict) and isinstance(block.get("text"), str)
        )
    return str(content)


def message_tokens(message: dict[str, object]) -> int:
    """Estimated tokens of one message: text plus tool-call arguments, at four characters a token."""
    chars = len(_text_of(message.get("content")))
    for call in message.get("tool_calls") or []:
        chars += len(json.dumps(call, ensure_ascii=False, default=str))
    return chars // 4


def request_tokens(messages: list[dict[str, object]], overhead: int = 0) -> int:
    """Estimated input tokens of a request. Images are not counted; their size is not in the text."""
    return overhead + sum(message_tokens(message) for message in messages)


def tools_overhead(tools: list[dict] | None) -> int:
    """Estimated tokens of the tool schemas sent with a request."""
    if not tools:
        return 0
    return len(json.dumps(tools, ensure_ascii=False, default=str)) // 4


def split_for_turn(messages: list[dict[str, object]]) -> tuple[list[dict], list[dict]]:
    """(earlier conversation, the current turn), system messages kept with the tail."""
    from processing.text.context.compact import split_prefix_tail

    return split_prefix_tail([dict(m) for m in messages], keep=1)


def fold(tail: list[dict[str, object]], summary: str) -> list[dict[str, object]]:
    """System messages, then one summary note, then the kept tail."""
    from processing.text.context.compact import apply_summary

    system = [m for m in tail if m.get("role") == "system"]
    body = [m for m in tail if m.get("role") != "system"]
    return [*system, *apply_summary(summary, body)]


def current_turn_start(messages: list[dict[str, object]]) -> int:
    """Index of the user message that opened the current turn (0 when there is none)."""
    for index in range(len(messages) - 1, -1, -1):
        if messages[index].get("role") == "user":
            return index
    return 0


def latest_round_start(messages: list[dict[str, object]]) -> int:
    """Index of the newest assistant message that made tool calls. Its results stay verbatim."""
    for index in range(len(messages) - 1, -1, -1):
        msg = messages[index]
        if msg.get("role") == "assistant" and msg.get("tool_calls"):
            return index
    return len(messages)


def elide_text(text: str) -> str | None:
    """Head and tail of a long result with a marker between, or None when it is short or done."""
    if len(text) <= TRIM_LIMIT_CHARS or ELIDED_MARK in text:
        return None
    return truncate_output(text, limit=TRIM_LIMIT_CHARS, saved_to=ELIDED_MARK)


def _trim_older_results(
    messages: list[dict[str, object]], limit: int, overhead: int
) -> tuple[list[dict[str, object]], int]:
    trimmed = list(messages)
    elided = 0
    start = current_turn_start(trimmed)
    end = latest_round_start(trimmed)
    for index in range(start, end):
        if request_tokens(trimmed, overhead) <= limit:
            break
        msg = trimmed[index]
        if msg.get("role") != "tool":
            continue
        short = elide_text(_text_of(msg.get("content")))
        if short is None:
            continue
        trimmed[index] = {**msg, "content": short}
        elided += 1
    return trimmed, elided


def fit_request(
    state: object,
    messages: list[dict[str, object]],
    budget: TurnBudget,
    *,
    overhead: int = 0,
    say: Say | None = None,
) -> Fit:
    """The request to send now, after trimming and compaction, or an overflow stop."""
    limit = budget.limit
    before = request_tokens(messages, overhead)
    if before <= limit:
        return Fit(messages)
    events = events_of(state)
    current = list(messages)

    current, elided = _trim_older_results(current, limit, overhead)
    after_trim = request_tokens(current, overhead)
    if elided:
        if events is not None:
            events.trim(
                tokens_before=before,
                tokens_after=after_trim,
                limit=limit,
                elided_results=elided,
            )
        if say is not None:
            say(f"(trimmed {elided} older tool result(s) to fit the context window)")

    if after_trim > limit and budget.summarize is not None:
        prefix, tail = split_for_turn(current)
        if prefix:
            summary = budget.summarize(prefix)
            if summary:
                current = fold(tail, summary)
                after_compact = request_tokens(current, overhead)
                if events is not None:
                    events.compaction(
                        dropped=prefix,
                        kept=tail,
                        tokens_before=after_trim,
                        tokens_after=after_compact,
                        summary=summary,
                    )
                if say is not None:
                    say(
                        f"(compacted {len(prefix)} earlier message(s) to fit the context window)"
                    )
            elif events is not None:
                events.compaction(
                    dropped=prefix,
                    kept=tail,
                    tokens_before=after_trim,
                    tokens_after=after_trim,
                    summary=None,
                    failed="not applied during the turn",
                )

    after = request_tokens(current, overhead)
    if after <= limit:
        return Fit(current)

    largest = max((message_tokens(m) for m in current), default=0)
    reason = (
        f"one item alone is about {largest} tokens"
        if largest + overhead > limit
        else "trimming and compaction did not free enough room"
    )
    text = (
        f"Turn stopped: the request needs about {after} tokens, but the model's window of "
        f"{budget.context_length} leaves {limit} for input after the {budget.reserve}-token "
        f"reply reserve ({reason}). Use /compact now, /clear, or a larger window (/setup ctx), "
        "then send the request again."
    )
    if events is not None:
        events.overflow(
            tokens_before=before,
            tokens_after=after,
            limit=limit,
            context_length=budget.context_length,
            reserve=budget.reserve,
            largest_item_tokens=largest,
            reason=reason,
        )
    return Fit(current, overflow=text)
