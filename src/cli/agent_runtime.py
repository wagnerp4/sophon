from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from backend.cancellable import RequestCancelled, cancel_scope
from backend.live_text import live_text
from backend.openai_compat import TRUNCATED_STOP_REASONS
from cli.advisor import (
    BEFORE_DONE,
    FAILURES,
    LOOP_GUARD,
    TURN_START,
    Advisor,
    Consult,
    advice_message,
)
from cli.chat_events import (
    advisor_event,
    completion_event,
    guard_event,
    model_span,
    tool_event,
    tool_scope,
)
from cli.chat_trace import ToolCallTrace, args_preview, tool_api_label
from cli.completion_check import CompletionCheck
from cli.hook_wiring import stop_hook_block, with_post_tool_context
from cli.request_budget import current_request_timeout_s
from cli.tool_guards import (
    CANCELLED_MESSAGE,
    RepeatGuard,
    parse_error_message,
    repeat_message,
)
from cli.turn_budget import TurnBudget, fit_request, tools_overhead
from cli.turn_events import (
    begin_tool_call,
    call_refused,
    live_tool_output,
    mark_refused,
    spend_usd_today,
    tool_started,
    tool_status,
    turn_usage,
)
from integrations.shell.refusal import RefusalGuard, refused_message, take_refusal
from integrations.shell.write_file import WRITE_FILE, loggable_args
from integrations.shell.write_policy import write_refusal


def content_to_text(content: object) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, dict):
                text = block.get("text")
                if isinstance(text, str):
                    parts.append(text)
            elif isinstance(block, str):
                parts.append(block)
        return "".join(parts)
    return str(content)


def vision_on(state: object) -> bool:
    """Whether the model of this session is sent images. /vision or SOPHON_VISION override auto."""
    from processing.vision.images import vision_enabled, vision_setting

    backend_id = str(getattr(state, "backend_id", "hf") or "hf")
    takes = False
    if backend_id == "hf":
        from backend.hf.backend import model_takes_images

        takes = model_takes_images(getattr(state, "model", None))
    override = vision_setting(str(getattr(state, "vision", "") or os.environ.get("SOPHON_VISION", "")))
    if override == "auto" and backend_id in ("ollama", "lmstudio"):
        from backend.image_input import server_takes_images

        return server_takes_images(backend_id, str(getattr(state, "server_model", None) or ""))
    return vision_enabled(backend_id, hf_takes_images=takes, override=override)


def prepare_images(state: object, messages: list[dict[str, object]]) -> list[dict[str, object]]:
    """Attached images for this call: none for a model that takes none, else only the latest few."""
    from processing.vision.images import image_keep, message_images, prepare

    if not any(message_images(message) for message in messages):
        return messages
    return prepare(messages, vision=vision_on(state), keep=image_keep())


def messages_for_server(messages: list[dict[str, object]]) -> list[dict[str, object]]:
    """Messages in the OpenAI chat format. A tool message cannot hold an image there, so what the
    tool results show follows them in one user message."""
    from processing.vision.images import message_images, openai_content

    out: list[dict[str, object]] = []
    shown: list[str] = []

    def flush_shown() -> None:
        if shown:
            out.append({"role": "user", "content": openai_content("What the tool results above show.", list(shown))})
            shown.clear()

    for msg in messages:
        role = str(msg.get("role") or "user")
        if role != "tool":
            flush_shown()
        item: dict[str, object] = {"role": role}
        if role == "tool":
            item["content"] = content_to_text(msg.get("content"))
            tcid = msg.get("tool_call_id")
            if tcid is not None:
                item["tool_call_id"] = str(tcid)
            name = msg.get("name")
            if name is not None:
                item["name"] = str(name)
            shown.extend(message_images(msg))
        elif role == "assistant" and msg.get("tool_calls"):
            content = msg.get("content")
            if content is None:
                item["content"] = None
            else:
                item["content"] = content_to_text(content)
            item["tool_calls"] = msg["tool_calls"]
        elif role == "user" and message_images(msg):
            item["content"] = openai_content(content_to_text(msg.get("content")), message_images(msg))
        else:
            item["content"] = content_to_text(msg.get("content"))
        out.append(item)
    flush_shown()
    return out


def inject_system_extra(
    call_messages: list[dict[str, object]], extra: str
) -> list[dict[str, object]]:
    has_system = any(m.get("role") == "system" for m in call_messages)
    if has_system:
        for m in call_messages:
            if m.get("role") == "system":
                prev = str(m.get("content") or "")
                m["content"] = (prev + "\n\n" + extra).strip()
                break
        return call_messages
    return [{"role": "system", "content": extra}, *call_messages]


def estimate_token_count(text: str) -> int:
    cleaned = (text or "").strip()
    if not cleaned:
        return 0
    return max(1, (len(cleaned) + 3) // 4)


def completion_token_counts(completion: object, *, text: str) -> tuple[int, int, str]:
    prompt_tokens = getattr(completion, "prompt_tokens", None)
    completion_tokens = getattr(completion, "completion_tokens", None)
    finish_reason = getattr(completion, "finish_reason", None)
    in_tok = int(prompt_tokens) if isinstance(prompt_tokens, int) else 0
    out_tok = int(completion_tokens) if isinstance(completion_tokens, int) else estimate_token_count(text)
    stop = str(finish_reason) if finish_reason else "stop"
    return in_tok, out_tok, stop


def completion_reasoning(completion: object) -> str | None:
    raw = getattr(completion, "reasoning", None)
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    return None


def tool_calls_openai_payload(tool_calls: list) -> list[dict[str, object]]:
    out: list[dict[str, object]] = []
    for call in tool_calls:
        name = getattr(call, "name", None) or ""
        call_id = getattr(call, "id", None) or name
        args = getattr(call, "arguments", None)
        if not isinstance(args, dict):
            args = {}
        out.append(
            {
                "id": str(call_id),
                "type": "function",
                "function": {
                    "name": str(name),
                    "arguments": json.dumps(args, ensure_ascii=False),
                },
            }
        )
    return out


def complete_chat_turn(state: object, messages: list[dict[str, object]], tools: list[dict] | None):
    from backend.energy.gate import guard_completion, record_completion
    from backend.openai_compat import ChatCompletionResult

    backend_id = getattr(state, "backend_id", "hf")
    params = getattr(state, "params", None)
    max_new_tokens = int(getattr(params, "max_new_tokens", 512) or 512)
    # 0 is a valid temperature (greedy decoding); only a missing value takes the default.
    raw_temperature = getattr(params, "temperature", None)
    temperature = 0.7 if raw_temperature is None else float(raw_temperature)
    top_p = float(getattr(params, "top_p", 1.0) or 1.0)
    purpose = str(getattr(state, "_energy_purpose", "chat") or "chat")
    blocked = guard_completion(state, max_new_tokens, purpose=purpose)
    if blocked:
        return ChatCompletionResult(text=blocked, finish_reason="energy")
    messages = prepare_images(state, messages)
    with model_span(
        state,
        messages=len(messages),
        tools=len(tools or []),
        max_new_tokens=max_new_tokens,
        temperature=temperature,
        request_messages=messages,
        request_tools=tools,
    ) as call:
        if backend_id == "hf":
            from backend.hf.backend import hf_chat_complete

            meta = getattr(state, "meta", None)
            result = hf_chat_complete(
                getattr(state, "processor", None),
                getattr(state, "model", None),
                messages,
                max_new_tokens=max_new_tokens,
                enable_thinking=bool(getattr(state, "enable_thinking", False)),
                temperature=temperature,
                top_p=top_p,
                top_k=getattr(params, "top_k", None),
                repetition_penalty=getattr(params, "repetition_penalty", None),
                seed=getattr(params, "seed", None),
                extra_specials=getattr(meta, "special_tokens", None) if meta is not None else None,
                eos_token_ids=(getattr(meta, "eos_token_ids", None) or None) if meta is not None else None,
                tools=tools,
            )
        else:
            from backend.chat_resolve import server_chat_complete
            from backend.model_tuning import tuning_of

            with cancel_scope(getattr(state, "turn_cancel", None)), live_text(
                call.live, call.live_thinking
            ):
                result = server_chat_complete(
                    backend_id,
                    model=str(getattr(state, "server_model", None) or ""),
                    messages=messages_for_server(messages),
                    max_new_tokens=max_new_tokens,
                    temperature=temperature,
                    top_p=top_p,
                    tools=tools,
                    timeout_s=current_request_timeout_s(),
                    **tuning_of(state).request_args(),
                )
        call.record(result)
    record_completion(state, result, purpose=purpose)
    return result


@dataclass
class ToolLoopOutcome:
    text: str
    elapsed_s: float
    spoke: bool
    prompt_tokens: int
    completion_tokens: int
    stop_reason: str
    reasoning: str | None
    tools: list[ToolCallTrace]
    rounds: int
    working: list[dict[str, object]] = field(default_factory=list)
    # The completion gate's verdict, "verified" or "unverified"; empty when no gate decided the end.
    completion_status: str = ""


def _stand_in_result(
    state: object,
    repeats: RepeatGuard,
    cancel: object,
    call: object,
    name: str,
    args: dict[str, Any],
    advisor: Advisor | None = None,
    refusals: RefusalGuard | None = None,
) -> str | None:
    """The result that replaces a call the guards stop, or None when the call may run."""
    if cancel is not None and cancel.is_set():  # type: ignore[attr-defined]
        guard_event(state, kind="cancelled", name=name, detail="stop requested before this tool ran")
        return CANCELLED_MESSAGE
    error = str(getattr(call, "parse_error", "") or "")
    if error:
        guard_event(state, kind="parse_error", name=name, detail=error)
        return parse_error_message(name, error)
    streak = repeats.observe(name, args)
    if repeats.fires(streak):
        guard_event(state, kind="repeat", name=name, detail=f"{streak} identical calls in a row")
        if advisor is not None:
            advisor.note_loop_guard()
        return repeat_message(name, streak)
    session = getattr(state, "shell_session", None)
    if refusals is not None and name == "shell_exec" and session is not None:
        stopped = refusals.blocked(str(args.get("command") or ""), session)
    elif refusals is not None and name == WRITE_FILE and session is not None:
        path = str(args.get("path") or "")
        stopped = refusals.blocked_write(path, write_refusal(session, path))
    else:
        return None
    if stopped is not None:
        refusal, count = stopped
        guard_event(
            state,
            kind="refusal",
            name=name,
            detail=f"{count} sandbox refusals on {refusal.target}; not run again ({refusal.rule})",
        )
        return refused_message(name, refusal, count)
    return None


def _task_text(call_messages: list[dict[str, object]]) -> str:
    """The text of the latest user message: the task this turn is for."""
    for message in reversed(call_messages):
        if message.get("role") == "user":
            return content_to_text(message.get("content"))
    return ""


def _ask_advisor(
    state: object,
    advisor: Advisor,
    trigger: str,
    say: Callable[[str], None] | None,
    detail: str = "",
) -> str | None:
    """Consult the advisor at one checkpoint; the advice text when it gave some, else None."""
    result: Consult = advisor.consult(trigger, detail)
    advisor_event(
        state,
        trigger=result.trigger,
        outcome=result.outcome,
        reason=result.reason,
        text=result.text,
        provider=advisor.config.provider,
        model=advisor.config.model,
    )
    if say is not None and result.outcome == "advised":
        say(f"(advisor, {trigger}): {result.text}")
    if say is not None and result.outcome == "error":
        say(f"(advisor unavailable: {result.reason})")
    return result.text if result.outcome == "advised" else None


def _advisor_checkpoint(
    state: object,
    advisor: Advisor,
    working: list[dict[str, object]],
    say: Callable[[str], None] | None,
) -> None:
    """After a round of tool calls: a loop guard that fired, or a failure streak, goes to the advisor."""
    for trigger in (LOOP_GUARD, FAILURES):
        if advisor.wants(trigger):
            advice = _ask_advisor(state, advisor, trigger, say)
            if advice:
                working.append(
                    {"role": "user", "content": advice_message(advice, trigger)}
                )


# What the history keeps for a reply the user stopped, so the turn still has an answer.
STOPPED_REPLY = "(stopped by the user)"

# A reply cut off by the token limit is continued this many times per turn, then the turn ends as
# truncated. A continuation is one more model call, not a tool round, so the round budget skips it.
TRUNCATION_CONTINUES = 2
TRUNCATION_REQUEST = (
    "Your last reply was cut off by the output token limit before it finished. Do not repeat it. "
    "Continue briefly: make the next tool call, or give a short final answer."
)
# A task run cut off while still reasoning, with no call made: a small local model then repeats the
# reasoning and runs out again, so the request names the one thing to do next (see TRUNCATION_PATH).
TRUNCATION_NUDGE = (
    "Your last reply ran out of output tokens while you were still reasoning, and it made no tool "
    "call. Stop reasoning now. Emit the next tool call immediately, in the tool-call format: the "
    "tool's name and a JSON object of its arguments. Do not restate the plan or the task."
)
TRUNCATION_PATH_NUDGE = "nudge"  # the task-mode request above
TRUNCATION_PATH_GENERIC = "generic"  # the request for every other cut-off reply

# A reply with a call marker that no call was read from is sent back this many times per turn.
# Each retry is a model call that spends a round, so the round cap bounds it too.
MALFORMED_CALL_RETRIES = 2
MALFORMED_CALL_STOP = "malformed_call"  # the loop's stop reason when the retries run out


def malformed_call_request(tools: list[dict], marker: str) -> str:
    """The request that names the call format after a reply held a call that did not parse."""
    names: list[str] = []
    for tool in tools or []:
        fn = tool.get("function") if isinstance(tool, dict) else None
        if isinstance(fn, dict) and isinstance(fn.get("name"), str):
            names.append(fn["name"])
    offered = f" Tools offered: {', '.join(sorted(names))}." if names else ""
    return (
        f"Your last reply held a tool call ({marker}) that could not be read, so it was not run. "
        "Send the call again as one complete block, with its opening and closing tags: "
        '<tool_call>{"name": "<tool name>", "arguments": {...}}</tool_call>.' + offered
    )


def run_tool_loop(
    state: object,
    call_messages: list[dict[str, object]],
    *,
    tools: list[dict],
    execute_tool: Callable[[object, Any], str],
    complete_turn: Callable[..., Any] | None = None,
    emit_think: Callable[[str], None] | None = None,
    emit_tool: Callable[[str, dict, str, float], None] | None = None,
    emit_line: Callable[[str], None] | None = None,
    budget: TurnBudget | None = None,
    advisor: Advisor | None = None,
    gate: CompletionCheck | None = None,
) -> ToolLoopOutcome:
    complete = complete_turn or complete_chat_turn
    quiet = bool(getattr(state, "quiet", False))
    say = None if quiet else emit_line
    overhead = tools_overhead(tools) if budget is not None else 0
    working = [dict(m) for m in call_messages]
    t0 = time.perf_counter()
    spoke = False
    text = ""
    prompt_tokens = 0
    completion_tokens = 0
    stop_reason = "stop"
    spend_before = spend_usd_today(state)
    reasoning_parts: list[str] = []
    tool_rows: list[ToolCallTrace] = []
    max_rounds = getattr(state, "tool_max_rounds", None)
    cancel = getattr(state, "turn_cancel", None)  # set by the TUI's Esc; the loop stops before its next tool
    repeats = RepeatGuard()
    refusals = RefusalGuard()  # per turn: the eval's attempt is one turn
    round_i = 0
    if advisor is not None:
        advisor.begin_turn(_task_text(call_messages))
        if advisor.wants(TURN_START):
            advice = _ask_advisor(state, advisor, TURN_START, say)
            if advice:
                working.append({"role": "user", "content": advice_message(advice, TURN_START)})
    stop_active = False  # a Stop hook has continued this turn: its next Stop run says so
    truncations = 0  # continuations spent on replies cut off by the token limit
    malformed_retries = 0  # retries spent on replies whose call did not parse
    while True:
        if cancel is not None and cancel.is_set():
            # An in-process backend has no request to close, so it must not be asked at all.
            text, stop_reason = STOPPED_REPLY, "cancelled"
            break
        try:
            if budget is not None:
                fit = fit_request(state, working, budget, overhead=overhead, say=say)
                working = fit.messages
                if fit.overflow is not None:
                    text = fit.overflow
                    stop_reason = "overflow"
                    break
            completion = complete(state, working, tools)
        except RequestCancelled:
            text, stop_reason = STOPPED_REPLY, "cancelled"
            break
        text = str(getattr(completion, "text", None) or "")
        in_tok, out_tok, stop_reason = completion_token_counts(completion, text=text)
        if in_tok > 0:
            prompt_tokens = in_tok
        completion_tokens += out_tok
        thought = completion_reasoning(completion)
        if thought and thought not in reasoning_parts:
            reasoning_parts.append(thought)
            if emit_think is not None and not quiet:
                emit_think(thought)
        tool_calls = list(getattr(completion, "tool_calls", None) or [])
        if stop_reason in TRUNCATED_STOP_REASONS:
            # Cut off mid-reply: not a final answer. Its calls are not run either, since a cut-off
            # call would act on half its arguments.
            detail = f"finish_reason={stop_reason}; {len(tool_calls)} tool call(s) not run"
            if truncations < TRUNCATION_CONTINUES:
                truncations += 1
                # Task mode with no call made: the reply is reasoning that never reached one.
                nudged = gate is not None and not tool_calls
                path = TRUNCATION_PATH_NUDGE if nudged else TRUNCATION_PATH_GENERIC
                guard_event(
                    state,
                    kind="truncated",
                    name="",
                    detail=(
                        f"{detail}; continuing ({truncations} of {TRUNCATION_CONTINUES}); "
                        f"path={path}"
                    ),
                )
                if say is not None:
                    say("(reply hit the token limit; asking the model to continue)")
                said = text if text.strip() else "(no reply)"
                working.append({"role": "assistant", "content": said})
                request = TRUNCATION_NUDGE if nudged else TRUNCATION_REQUEST
                working.append({"role": "user", "content": request})
                continue
            guard_event(
                state,
                kind="truncated",
                name="",
                detail=f"{detail}; still cut off after {TRUNCATION_CONTINUES} continuations",
            )
            if say is not None:
                say("(reply still cut off by the token limit; the turn ends)")
            break
        malformed = str(getattr(completion, "malformed_call", "") or "")
        if malformed and not tool_calls:
            # A call that did not parse is not a final answer: the model gets the format back.
            spent = malformed_retries >= MALFORMED_CALL_RETRIES
            if spent or (max_rounds is not None and round_i >= max_rounds):
                guard_event(
                    state,
                    kind="parse_error",
                    name="",
                    detail=f"text tool call not read ({malformed}); retries used, the turn ends",
                )
                if say is not None:
                    say("(a tool call in the reply could not be read; the turn ends)")
                stop_reason = MALFORMED_CALL_STOP
                break
            malformed_retries += 1
            round_i += 1
            guard_event(
                state,
                kind="parse_error",
                name="",
                detail=(
                    f"text tool call not read ({malformed}); asking the model to send it again "
                    f"({malformed_retries} of {MALFORMED_CALL_RETRIES}); path=malformed-retry"
                ),
            )
            if say is not None:
                say("(a tool call in the reply could not be read; asking the model to send it again)")
            working.append({"role": "assistant", "content": text if text.strip() else "(no reply)"})
            working.append({"role": "user", "content": malformed_call_request(tools, malformed)})
            continue
        if not tool_calls:
            # Before declaring done: a turn that used tools gets one look from the advisor.
            if advisor is not None and advisor.turn.actions and advisor.wants(BEFORE_DONE):
                advice = _ask_advisor(state, advisor, BEFORE_DONE, say)
                if advice:
                    working.append({"role": "assistant", "content": text if text.strip() else "(no reply)"})
                    working.append({"role": "user", "content": advice_message(advice, BEFORE_DONE)})
                    continue
            # Stop hooks may keep the turn going. Each continuation spends a round, so it is bounded.
            reason = stop_hook_block(state, text, active=stop_active)
            if reason and (max_rounds is None or round_i < max_rounds):
                working.append({"role": "assistant", "content": text or None})
                working.append({"role": "user", "content": f"A hook stopped this reply: {reason}"})
                round_i += 1
                stop_active = True
                continue
            # Task mode: a final answer must show the work is done. Bounded by the gate's cap.
            if gate is not None:
                decision = gate.on_final_answer()
                completion_event(
                    state,
                    outcome=decision.outcome,
                    checks=gate.checks_sent,
                    max_checks=gate.max_checks,
                    actions=gate.actions,
                )
                if decision.continues:
                    working.append({"role": "assistant", "content": text if text.strip() else "(no reply)"})
                    working.append({"role": "user", "content": decision.message})
                    continue
            break
        if gate is not None:
            gate.count_actions(len(tool_calls))
        assistant_msg: dict[str, object] = {
            "role": "assistant",
            "content": text if text.strip() else None,
            "tool_calls": tool_calls_openai_payload(tool_calls),
        }
        working.append(assistant_msg)
        for call in tool_calls:
            name = str(getattr(call, "name", "") or "")
            args = getattr(call, "arguments", None)
            if not isinstance(args, dict):
                args = {}
            stand_in = _stand_in_result(
                state, repeats, cancel, call, name, args, advisor, refusals
            )
            if stand_in is not None:
                # The guard stopped the call before it ran: it still gets its one tool.call.
                stopped = "failed" if str(getattr(call, "parse_error", "") or "") else "refused"
                tool_event(
                    state,
                    name=name or "unknown",
                    api=tool_api_label(name),
                    args=loggable_args(name, args),
                    result=stand_in,
                    ok=False,
                    latency_s=0.0,
                    status=stopped,
                )
                working.append(
                    {
                        "role": "tool",
                        "tool_call_id": str(getattr(call, "id", None) or name),
                        "name": str(name),
                        "content": stand_in,
                    }
                )
                if advisor is not None:
                    advisor.observe_call(name or "unknown", args_preview(name, args), False, stand_in)
                continue
            if name == "speak":
                spoke = True
            tool_t0 = time.perf_counter()
            if hasattr(state, "tool_images"):
                state.tool_images = []  # only what this call's executor leaves goes with its result
            shell_session = getattr(state, "shell_session", None)
            if shell_session is not None:
                take_refusal(shell_session)  # clear a refusal left by an earlier call
            begin_tool_call(state)
            with tool_scope(state) as tool_span:
                tool_started(
                    state,
                    name=name or "unknown",
                    api=tool_api_label(name),
                    args=loggable_args(name, args),
                    span_id=tool_span,
                )
                with live_tool_output(state, tool_span):
                    result = execute_tool(state, call)
            refusal = take_refusal(shell_session) if shell_session is not None else None
            if refusal is not None:
                refusals.record(refusal)
                mark_refused(state)
            result = with_post_tool_context(state, name, args, str(result))
            latency = time.perf_counter() - tool_t0
            status = tool_status(str(result), refused=call_refused(state))
            row = ToolCallTrace(
                name=name or "unknown",
                api=tool_api_label(name),
                args_preview=args_preview(name, args),
                ok=not str(result).lower().startswith("error:"),
                latency_s=latency,
                permission=str(getattr(state, "last_permission", "") or ""),
            )
            tool_rows.append(row)
            if advisor is not None:
                advisor.observe_call(row.name, row.args_preview, row.ok, str(result))
            tool_event(
                state,
                name=row.name,
                api=row.api,
                args=loggable_args(name, args),
                result=str(result),
                ok=row.ok,
                latency_s=latency,
                span_id=tool_span,
                status=status,
            )
            if emit_tool is not None and not quiet:
                emit_tool(name or "unknown", args, str(result), latency)
            tool_message: dict[str, object] = {
                "role": "tool",
                "tool_call_id": str(getattr(call, "id", None) or name),
                "name": str(name),
                "content": result,
            }
            from processing.vision.images import attach

            # Left there by the tool's executor, pinned now: only these bytes go with the result.
            # One that cannot go is named in the result, so the model does not think it saw it.
            images: list[str] = []
            for path in getattr(state, "tool_images", None) or []:
                try:
                    problem = attach(path)
                except (OSError, TypeError, ValueError) as exc:
                    problem = f"{path}: {exc}"
                if problem:
                    tool_message["content"] = f"{tool_message['content']}\n(image not attached: {problem})"
                else:
                    images.append(path)
            if images:
                tool_message["images"] = images
            if getattr(state, "tool_images", None):
                state.tool_images = []
            working.append(tool_message)
        if advisor is not None:
            _advisor_checkpoint(state, advisor, working, say)
        round_i += 1
        if cancel is not None and cancel.is_set():
            if emit_line is not None and not quiet:
                emit_line("(tool loop cancelled)")
            stop_reason = "cancelled"
            break
        if max_rounds is not None and round_i >= max_rounds:
            guard_event(
                state,
                kind="round_cap",
                name="",
                detail=f"{max_rounds} tool round(s); final answer requested without tools",
            )
            if emit_line is not None and not quiet:
                emit_line("(tool loop hit max rounds; requesting final answer)")
            try:
                if budget is not None:
                    fit = fit_request(state, working, budget, say=say)
                    working = fit.messages
                    if fit.overflow is not None:
                        text = fit.overflow
                        stop_reason = "overflow"
                        break
                completion = complete(state, working, None)
            except RequestCancelled:
                text, stop_reason = STOPPED_REPLY, "cancelled"
                break
            text = str(getattr(completion, "text", None) or text)
            in_tok, out_tok, stop_reason = completion_token_counts(completion, text=text)
            if in_tok > 0:
                prompt_tokens = in_tok
            completion_tokens += out_tok
            thought = completion_reasoning(completion)
            if thought and thought not in reasoning_parts:
                reasoning_parts.append(thought)
                if emit_think is not None and not quiet:
                    emit_think(thought)
            break
    elapsed = time.perf_counter() - t0
    if not str(text).strip() and spoke:
        text = "(spoken via speak tool)"
    if completion_tokens <= 0:
        completion_tokens = estimate_token_count(text)
    reasoning = "\n---\n".join(reasoning_parts) if reasoning_parts else None
    turn_usage(
        state,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        rounds=round_i,
        elapsed_s=elapsed,
        spend_before=spend_before,
    )
    return ToolLoopOutcome(
        text=text,
        elapsed_s=elapsed,
        spoke=spoke,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        stop_reason=stop_reason,
        reasoning=reasoning,
        tools=tool_rows,
        rounds=round_i,
        working=working,
        completion_status=gate.status if gate is not None else "",
    )
