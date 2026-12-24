from __future__ import annotations

import os
import re
from typing import Any

SUMMARY_MARK = "Conversation summary (compacted):"

# Pinned constraints are copied from the user's own sentences, never written by the summarizer:
# a model rewrite drifts (governance decay after compaction), so the section is rebuilt in code.
PINNED_HEADING = "Pinned constraints (user-stated, verbatim):"
PINNED_RESTATE_HEADING = "Constraints in force (restated from the summary):"
MAX_PIN_CHARS = 300
_SENTENCE_BREAK = re.compile(r"(?<=[.!?])\s+|\n+")
_FENCED_BLOCK = re.compile(r"```.*?```", re.DOTALL)
_CONSTRAINT_CUE = re.compile(
    r"\b(?:don'?t|do not|never|always|must|must not|mustn'?t|should not|shouldn'?t"
    r"|avoid|make sure|only use|only touch|cannot|can'?t)\b",
    re.IGNORECASE,
)


def keep_turns() -> int:
    raw = os.environ.get("SOPHON_COMPACT_KEEP_TURNS", "6").strip()
    try:
        value = int(raw)
    except ValueError:
        return 6
    return value if value > 0 else 6


def compact_ratio() -> float:
    raw = os.environ.get("SOPHON_COMPACT_RATIO", "0.70").strip()
    try:
        value = float(raw)
    except ValueError:
        return 0.70
    if value <= 0 or value >= 1:
        return 0.70
    return value


def env_auto_enabled() -> bool:
    raw = os.environ.get("SOPHON_COMPACT", "1").strip().lower()
    return raw not in ("0", "false", "no", "off")


def estimate_tokens(messages: list[dict[str, Any]]) -> int:
    chars = 0
    for message in messages:
        chars += len(str(message.get("content") or ""))
    return max(1, chars // 4)


def split_prefix_tail(
    messages: list[dict[str, Any]],
    keep: int,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    system = [dict(item) for item in messages if item.get("role") == "system"]
    body = [dict(item) for item in messages if item.get("role") != "system"]
    user_indexes = [
        index
        for index, item in enumerate(body)
        if item.get("role") == "user"
        and not str(item.get("content") or "").startswith(SUMMARY_MARK)
    ]
    if len(user_indexes) <= keep:
        return [], system + body
    cut = user_indexes[-keep]
    return body[:cut], system + body[cut:]


def should_compact(
    messages: list[dict[str, Any]],
    *,
    context_length: int,
    keep: int | None = None,
    ratio: float | None = None,
) -> bool:
    prefix, _tail = split_prefix_tail(messages, keep if keep is not None else keep_turns())
    if not prefix:
        return False
    limit = max(int(context_length), 1) * (ratio if ratio is not None else compact_ratio())
    return estimate_tokens(messages) > limit


def summary_messages(prefix: list[dict[str, Any]]) -> list[dict[str, Any]]:
    lines = [
        "Summarize this conversation prefix.",
        "List decisions, file paths, and open TODOs.",
        f"Do not write a '{PINNED_HEADING}' section; the system keeps the user's constraints itself.",
        "Do not invent tool results.",
        "",
    ]
    for item in prefix:
        role = str(item.get("role") or "user")
        content = str(item.get("content") or "").strip()
        if not content:
            continue
        lines.append(f"{role}: {content}")
    return [
        {
            "role": "system",
            "content": (
                "You compact an older chat prefix into one note. "
                "Keep decisions, paths, and open TODOs. Do not invent tool results."
            ),
        },
        {"role": "user", "content": "\n".join(lines)},
    ]


def apply_summary(summary: str, tail: list[dict[str, Any]]) -> list[dict[str, Any]]:
    note = SUMMARY_MARK + "\n" + summary.strip()
    return [{"role": "user", "content": note}, *tail]


def user_constraints(messages: list[dict[str, Any]]) -> list[str]:
    """The user's own sentences that state a constraint, verbatim and in order, without repeats."""
    found: list[str] = []
    for item in messages:
        if item.get("role") != "user":
            continue
        content = str(item.get("content") or "")
        if content.startswith(SUMMARY_MARK):
            continue
        # Code is not a statement of intent: drop fenced blocks, and an unclosed fence to the end.
        prose = _FENCED_BLOCK.sub("\n", content).split("```", 1)[0]
        for piece in _SENTENCE_BREAK.split(prose):
            sentence = piece.strip()
            if not sentence or len(sentence) > MAX_PIN_CHARS:
                continue
            if _CONSTRAINT_CUE.search(sentence):
                found.append(sentence)
    return list(dict.fromkeys(found))


def pinned_in(text: str, heading: str = PINNED_HEADING) -> list[str]:
    """The pinned lines of a note, exactly as they were written; other lines are ignored."""
    pins: list[str] = []
    inside = False
    for line in text.splitlines():
        if line.strip() == heading:
            inside = True
            continue
        if inside and line.startswith('- "') and line.endswith('"') and len(line) > 4:
            pins.append(line[3:-1])
        elif inside and line.strip():
            inside = False
    return pins


def render_pinned(pins: list[str], heading: str = PINNED_HEADING) -> str:
    """The pinned block: a heading, then one quoted line per constraint."""
    return "\n".join([heading, *(f'- "{pin}"' for pin in pins)])


def _without_pinned_section(summary: str) -> str:
    """The summary with any constraints section the model wrote removed."""
    kept: list[str] = []
    inside = False
    for line in summary.splitlines():
        if line.strip() == PINNED_HEADING:
            inside = True
            continue
        if inside and line.startswith('- "'):
            continue
        inside = False
        kept.append(line)
    return "\n".join(kept).rstrip()


def pin_summary(summary: str, prefix: list[dict[str, Any]]) -> str:
    """The summary with the pinned constraints of the prefix appended, carried forward unchanged.

    Constraints from earlier summary notes come first, in their stored bytes, then new ones from
    the user's messages. The summarizer's own constraints section is dropped.
    """
    carried: list[str] = []
    for item in prefix:
        content = str(item.get("content") or "")
        if item.get("role") == "user" and content.startswith(SUMMARY_MARK):
            carried.extend(pinned_in(content))
    pins = list(dict.fromkeys([*carried, *user_constraints(prefix)]))
    body = _without_pinned_section(summary)
    if not pins:
        return body
    return f"{body}\n\n{render_pinned(pins)}" if body else render_pinned(pins)


def restate_block(messages: list[Any]) -> str | None:
    """The pinned constraints of the summary notes in a request, for restating near its end."""
    pins: list[str] = []
    for item in messages:
        if not isinstance(item, dict):
            continue
        content = str(item.get("content") or "")
        if item.get("role") == "user" and content.startswith(SUMMARY_MARK):
            pins.extend(pinned_in(content))
    unique = list(dict.fromkeys(pins))
    return render_pinned(unique, PINNED_RESTATE_HEADING) if unique else None


def estimate_summary_usd(provider: str, model: str, prefix: list[dict[str, Any]]) -> tuple[float, str]:
    from backend.energy.gate import estimate_usd

    tokens = estimate_tokens(prefix)
    return estimate_usd(provider, model, tokens, 800)
