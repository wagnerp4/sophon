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

    trusted = project_skills_trusted(root)
    hook_set = load_hook_set(
        project_root=root, project_trusted=trusted, cli_paths=tuple(cli_paths)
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
    return engine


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
