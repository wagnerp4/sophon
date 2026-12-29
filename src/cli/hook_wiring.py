"""Attach the hooks to a session (phase 1: PreToolUse): config, trust, sandbox and the event log.

Shared by chat (cli.chat, at session start) and headless runs (cli.headless_run). The hooks
package stays pure; this module is where the session's trust, sandbox and log are decided.
"""

from __future__ import annotations

import shlex
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from hooks.config import load_hook_set
from hooks.contract import HookResult
from hooks.engine import HookEngine
from hooks.runner import Confine

HOOK_RUN_EVENT = "hook.run"
HOOK_CONFIG_EVENT = "hook.config"
_STDERR_CHARS = 2_000


def project_hooks_root(state: object) -> Path:
    """The repo whose .sophon hooks a chat loads: the repo of the folder it was launched in (or of
    its editor workspace). AGENTS.md and project skills use the same root, so one trust decides all
    three. Not the sophon checkout the chat runs from."""
    from cli.rules_commands import _start_dir
    from processing.text.context.rules import repo_root

    return repo_root(_start_dir(state))


def attach_hooks(
    state: object,
    root: Path,
    *,
    events: Any,
    cli_paths: Sequence[Path] = (),
) -> HookEngine | None:
    """Load the hooks for root and set them on the session's harness. None when there are none.

    events is the session's ChatEvents (or None). Problems with the config are logged there, or
    printed to stderr when no log is open, so a broken hook file is never silent.
    """
    from cli.rules_commands import project_skills_trusted
    from harness import ensure_harness
    from hooks.approval import approved_hashes

    trusted = project_skills_trusted(root)
    hook_set = load_hook_set(
        project_root=root,
        project_trusted=trusted,
        cli_paths=tuple(cli_paths),
        project_approved=approved_hashes(root),
    )
    for problem in hook_set.problems:
        _note(events, HOOK_CONFIG_EVENT, {"problem": problem})
    if not hook_set.specs:
        return None
    harness = ensure_harness(state)
    engine = HookEngine(
        hook_set.specs,
        session_id=_session_id(events),
        cwd=root,
        confine=sandbox_confiner(harness),
        on_run=_run_logger(events),
    )
    harness.hooks = engine
    state.hooks = engine
    _start_session(engine, events)
    return engine


def _start_session(engine: HookEngine, events: Any) -> None:
    """SessionStart: its context goes to the first prompt. A block here is logged, not enforced."""
    verdict = engine.run_event("SessionStart", {"source": "startup"})
    engine.keep_session_context(verdict.contexts)


def hooks_of(state: object) -> HookEngine | None:
    engine = getattr(state, "hooks", None)
    return engine if isinstance(engine, HookEngine) else None


def apply_prompt_hook(state: object, messages: list[dict[str, Any]]) -> str:
    """UserPromptSubmit on the last message, which must be the user's prompt.

    Returns "" when the prompt may go on. Returns the reason when a hook blocked it; the prompt is
    then removed from messages. Otherwise any context goes on the prompt, with the session context
    from SessionStart the first time.
    """
    engine = hooks_of(state)
    if engine is None or not messages or messages[-1].get("role") != "user":
        return ""
    message = messages[-1]
    # A generation can run again without a new prompt (a command that asks for one); check each once.
    if getattr(state, "hook_checked_prompt", None) is message:
        return ""
    state.hook_checked_prompt = message
    prompt = message.get("content")
    text = prompt if isinstance(prompt, str) else ""
    verdict = engine.run_event("UserPromptSubmit", {"prompt": text})
    if verdict.blocked:
        messages.pop()
        state.turn_dropped = True  # type: ignore[attr-defined]
        return verdict.reason
    contexts = [*engine.take_session_context(), *verdict.contexts]
    if contexts and isinstance(prompt, str):
        message["content"] = "\n\n".join([prompt, *contexts])
    return ""


def stop_hook_block(state: object, last_text: str, *, active: bool) -> str:
    """Stop: the reason a hook gave for not ending the turn, or "" to end it."""
    engine = hooks_of(state)
    if engine is None:
        return ""
    verdict = engine.run_event(
        "Stop", {"last_assistant_message": last_text, "stop_hook_active": active}
    )
    return verdict.reason if verdict.blocked else ""


def with_post_tool_context(
    state: object, tool: str, arguments: dict[str, Any], result: str
) -> str:
    """PostToolUse: the tool result, with any hook context added after it (it cannot be replaced)."""
    engine = hooks_of(state)
    if engine is None:
        return result
    verdict = engine.run_event(
        "PostToolUse",
        {"tool_name": tool, "tool_input": arguments, "tool_response": result},
        tool=tool,
    )
    if not verdict.contexts:
        return result
    return "\n".join([result, *(f"[hook] {text}" for text in verdict.contexts)])


def _session_id(events: Any) -> str:
    log = getattr(events, "log", None)
    session = getattr(log, "session_id", None)
    if session:
        return str(session)
    from cli.host.event_log import new_span_id

    return new_span_id()


def sandbox_confiner(harness: Any) -> Confine:
    """Wrap a hook's argv in the session's sandbox profile, as a shell command is wrapped.

    full: the hook runs as the user. vm: the host has no VM for a hook, so it runs read-only.
    Read-only and workspace-write use the same Landlock or bubblewrap or Seatbelt builders as
    shell commands. Windows has no confined hook runner yet, so a hook there fails (its on_failure
    decides what that means) rather than running unconfined.
    """

    def confine(
        argv: list[str], cwd: Path
    ) -> tuple[list[str], dict[str, str] | None] | str:
        profile = harness.sandbox_profile
        if profile is None:
            return harness.resolve_sandbox().error or "error: sandbox unavailable"
        if profile.mode == "full":
            return list(argv), None
        if sys.platform == "win32":
            return "error: sandboxed hooks are not supported on Windows yet"
        from integrations.shell.sandbox import (
            confined_env,
            linux_confined_argv,
            seatbelt_confined_argv,
        )

        mode = "workspace-write" if profile.mode == "workspace-write" else "read-only"
        workspace = harness.workspace_path()
        build = (
            seatbelt_confined_argv if sys.platform == "darwin" else linux_confined_argv
        )
        built = build(
            shlex.join(argv),
            workspace=workspace,
            cwd=cwd,
            mode=mode,
            backend=profile.shell_backend,
        )
        if isinstance(built, str):
            return built
        return built, confined_env(workspace)

    return confine


def _run_logger(events: Any):
    def log_run(result: HookResult, context: dict[str, object]) -> None:
        spec = result.spec
        data: dict[str, Any] = {
            "event": spec.event,
            "tool": context.get("tool", ""),
            "hook": spec.origin,
            "source": spec.source,
            "argv0": spec.argv[0],
            "exit_code": result.exit_code,
            "decision": result.decision,
            "blocks": result.blocks,
            "reason": result.reason,
            "failure": result.failure,
            "on_failure": spec.on_failure,
            "timed_out": result.timed_out,
            "duration_s": result.duration_s,
            "stderr": result.stderr[:_STDERR_CHARS],
        }
        _note(
            events,
            HOOK_RUN_EVENT,
            data,
            stderr_summary=_summary(result) if result.blocks or result.failed else "",
        )

    return log_run


def _summary(result: HookResult) -> str:
    what = result.reason or result.failure
    return (
        f"hook {result.spec.origin}: {'blocked' if result.blocks else 'failed'}: {what}"
    )


def _note(
    events: Any, event_type: str, data: dict[str, Any], *, stderr_summary: str = ""
) -> None:
    """Write to the event log when one is open; otherwise say the important part on stderr."""
    log = getattr(events, "log", None)
    if log is not None and not log.closed:
        log.emit(event_type, data=data)
        return
    if event_type == HOOK_CONFIG_EVENT:
        print(f"(hooks: {data['problem']})", file=sys.stderr)
    elif stderr_summary:
        print(f"({stderr_summary})", file=sys.stderr)
