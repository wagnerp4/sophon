"""The hooks a suite runs: the one hooks file the suite names, and nothing else.

A suite's result must not depend on the developer's own hooks, so the user's hooks file is never
read here, and the repo's is not read either (the attempt's workdir is not trusted). The report
records the file's digest and each hook's event, matcher and failure rule. The commands are left
out, since they may carry secret-shaped arguments.
"""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from cli.hook_wiring import sandbox_confiner
from hooks.config import HookSpec, load_hook_set
from hooks.contract import HookResult
from hooks.engine import HookEngine


@dataclass(frozen=True)
class SuiteHooks:
    """The hooks named by a suite: their specs, and the digest of the file they came from."""

    specs: tuple[HookSpec, ...]
    file_sha256: str


def load_suite_hooks(path: Path) -> tuple[SuiteHooks | None, str]:
    """The suite's hooks from one file, or None with the problem. Any problem is returned, so a
    suite never runs with some of its hooks silently dropped."""
    hook_set = load_hook_set(
        project_root=path.parent,
        project_trusted=False,
        # The user's file is replaced by the null device: a suite runs only the hooks it names.
        user_path=Path(os.devnull),
        cli_paths=(path,),
    )
    if hook_set.problems:
        return None, "; ".join(hook_set.problems)
    try:
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError as exc:
        return None, f"{path}: cannot read ({exc.__class__.__name__})"
    return SuiteHooks(specs=hook_set.specs, file_sha256=digest), ""


def attach_suite_hooks(
    state: Any, harness: Any, workdir: Path, hooks: SuiteHooks, runs: list[HookResult]
) -> None:
    """Give one attempt the suite's hooks: the gate's PreToolUse, and the loop's PostToolUse and
    Stop. Each run is appended to runs, so the attempt can count what ran and what blocked."""
    engine = HookEngine(
        hooks.specs,
        session_id="eval",
        cwd=workdir,
        confine=sandbox_confiner(harness),
        on_run=lambda result, _context: runs.append(result),
    )
    harness.hooks = engine
    state.hooks = engine


def hook_record(hooks: SuiteHooks | None) -> dict[str, Any]:
    """The hook set for the harness spec: the file's digest, and each hook without its command."""
    if hooks is None:
        return {"file_sha256": None, "hooks": []}
    return {
        "file_sha256": hooks.file_sha256,
        "hooks": [
            {
                "event": spec.event,
                "matcher": list(spec.matcher)
                if isinstance(spec.matcher, tuple)
                else spec.matcher,
                "timeout_s": spec.timeout_s,
                "on_failure": spec.on_failure,
            }
            for spec in hooks.specs
        ],
    }
