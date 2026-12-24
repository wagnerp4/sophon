"""`/hooks` in chat and `sophon-cli hooks`: show which project hooks the human has approved.

HOOK-5. A repo's project hooks run only after the human accepts each one by content hash
(hooks.approval). This module shows the state (what is approved, what changed since the last
approval, as a diff) and records an approval. Chat and the terminal share these functions.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from hooks.approval import (
    approved_hashes,
    read_project_hooks_text,
    read_record,
    record_approval,
    snapshot_diff,
)
from hooks.config import SOURCE_PROJECT, hook_hash, parse_hooks_text, project_hooks_path

_MAX_DIFF_LINES = 200
_USAGE = "usage: /hooks [status | approve]"


def _shown(value: object) -> str:
    from cli.host.launch import escape_controls

    return escape_controls(str(value))


def status_lines(root: Path) -> list[str]:
    """What the repo's project hooks are, and whether each is approved. Repo text is escaped."""
    from cli.key_prompt import redact_secrets
    from cli.rules_commands import project_skills_trusted

    path = project_hooks_path(root)
    lines = [f"project hooks: {_shown(path)}"]
    record = read_record()
    if record.problem:
        lines.append(
            f"approval record unusable, nothing approved: {_shown(record.problem)}"
        )
    text = read_project_hooks_text(root)
    if not text:
        lines.append("no project hook file in this repo")
        return lines
    trusted = project_skills_trusted(root)
    lines.append(
        "repo trusted: yes"
        if trusted
        else "repo trusted: no (run /rules trust: project hooks load only in a trusted repo)"
    )
    approved = approved_hashes(root)
    parsed = parse_hooks_text(text, source=SOURCE_PROJECT, origin=str(path))
    for spec in parsed.specs:
        state = "approved" if hook_hash(spec) in approved else "NOT approved"
        word = _shown(spec.argv[0]) if spec.argv else "?"
        lines.append(f"  {state}: {spec.event} runs {word}")
    for problem in parsed.problems:
        lines.append(f"  problem: {_shown(problem)}")
    diff = snapshot_diff(root, text)
    if diff:
        lines.append("changed since the last approval:")
        diff_lines = redact_secrets(diff).splitlines()
        lines += [f"  {_shown(line)}" for line in diff_lines[:_MAX_DIFF_LINES]]
        if len(diff_lines) > _MAX_DIFF_LINES:
            lines.append(f"  ... {len(diff_lines) - _MAX_DIFF_LINES} more diff lines")
    if any(hook_hash(spec) not in approved for spec in parsed.specs):
        lines.append(
            "approve the current file with /hooks approve (sophon-cli hooks approve)"
        )
    return lines


def approve(root: Path) -> tuple[bool, str]:
    """Accept the repo's project hook file as it is now. (ok, message)."""
    from cli.rules_commands import project_skills_trusted

    if not project_skills_trusted(root):
        return (
            False,
            "hooks: trust this repo first (/rules trust); project hooks load only there",
        )
    text = read_project_hooks_text(root)
    if not text:
        return False, "hooks: no project hook file to approve"
    error = record_approval(root, text)
    if error:
        return False, f"hooks: {_shown(error)}"
    count = len(parse_hooks_text(text, source=SOURCE_PROJECT, origin="approve").specs)
    return True, (
        f"hooks: approved {count} project hook(s) in {_shown(root)}; "
        "they run from the next session"
    )


def hooks_root() -> Path:
    """The directory whose .sophon/hooks.yaml the chat loads: the root chat passes to
    hook_wiring.attach_hooks, so the approval shown here is the one the session checks."""
    from utils.device.env_bootstrap import sophon_project_root

    return sophon_project_root()


def handle_hooks(state: Any, arg: str) -> bool:
    """/hooks [status | approve]. Returns False: a command never ends the chat turn."""
    from cli.chat import _emit

    parts = (arg or "").split()
    sub = parts[0].lower() if parts else ""
    root = hooks_root()
    if sub in ("", "status"):
        for line in status_lines(root):
            _emit(line)
    elif sub == "approve":
        _emit(approve(root)[1])
    else:
        _emit(_USAGE)
    return False
