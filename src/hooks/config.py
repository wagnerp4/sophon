"""Hook configuration: which command runs on which event (hooks, phase 1).

Pure loader: no ``cli`` imports. Every read that can fail is contained and reported as a problem
string; nothing here raises on a malformed file. Trust is decided by the caller: the project file
is only read when the caller says the root is trusted (cli.rules_commands, the AGENTS.md gate).
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from harness.policy import HARNESS_DIRNAME, HOOKS_FILE

HOOKS_FILENAME = HOOKS_FILE
EVENTS = ("SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse", "Stop")
TOOL_EVENTS = frozenset({"PreToolUse", "PostToolUse"})
DEFAULT_TIMEOUT_S = 600.0
MAX_TIMEOUT_S = 600.0
ON_FAILURE_VALUES = ("allow", "block")
SOURCE_USER = "user"
SOURCE_PROJECT = "project"
SOURCE_CLI = "cli"
_MAX_CONFIG_BYTES = 256 * 1024
_KNOWN_KEYS = frozenset({"matcher", "command", "timeout", "on_failure"})


@dataclass(frozen=True)
class HookSpec:
    """One configured hook: an event, an argv to run, and what a failure means."""

    event: str
    argv: tuple[str, ...]
    matcher: str | tuple[str, ...] | None
    timeout_s: float
    on_failure: str
    source: str
    origin: str  # the file it came from, for the log and for problem messages

    def matches_tool(self, tool: str) -> bool:
        """True when this hook applies to a tool call (no matcher means every tool)."""
        if self.matcher is None:
            return True
        if isinstance(self.matcher, tuple):
            return tool in self.matcher
        return re.fullmatch(self.matcher, tool) is not None


@dataclass(frozen=True)
class HookSet:
    specs: tuple[HookSpec, ...] = ()
    problems: tuple[str, ...] = ()


@dataclass
class _Collector:
    specs: list[HookSpec] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)


def user_hooks_path() -> Path:
    """User-level hooks, outside any repo: always read. Resolved at call time (HOME)."""
    return Path.home() / HARNESS_DIRNAME / HOOKS_FILENAME


def project_hooks_path(project_root: Path) -> Path:
    """Repo-level hooks. Read only for a trusted root; models may not edit it (policy.is_policy_path)."""
    return Path(project_root) / HARNESS_DIRNAME / HOOKS_FILENAME


def hook_hash(spec: HookSpec) -> str:
    """Content hash of what a hook does (HOOK-5): event, argv, matcher, timeout and on_failure.

    Not the file or the position: a reordered file keeps its approvals, and any edit to what a
    hook runs or how it is judged gives it a new hash.
    """
    matcher = list(spec.matcher) if isinstance(spec.matcher, tuple) else spec.matcher
    payload = {
        "event": spec.event,
        "argv": list(spec.argv),
        "matcher": matcher,
        "timeout": spec.timeout_s,
        "on_failure": spec.on_failure,
    }
    text = json.dumps(payload, sort_keys=True, ensure_ascii=True)
    return hashlib.sha256(text.encode("ascii")).hexdigest()


def load_hook_set(
    *,
    project_root: Path,
    project_trusted: bool,
    user_path: Path | None = None,
    cli_paths: tuple[Path, ...] = (),
    project_approved: frozenset[str] = frozenset(),
) -> HookSet:
    """Hooks from the user file, the command line, and (when trusted) the project file.

    Order: user, then project, then command line. Within a file, config order is kept.
    A project hook also needs its hash in project_approved (see hooks.approval); the others are
    skipped and reported as problems. User and command-line hooks need no approval.
    """
    collector = _Collector()
    _read_file(user_path or user_hooks_path(), SOURCE_USER, collector)
    if project_trusted:
        _read_file(
            project_hooks_path(project_root),
            SOURCE_PROJECT,
            collector,
            approved=project_approved,
        )
    for path in cli_paths:
        _read_file(Path(path), SOURCE_CLI, collector)
    return HookSet(tuple(collector.specs), tuple(collector.problems))


def _read_file(
    path: Path,
    source: str,
    collector: _Collector,
    *,
    approved: frozenset[str] | None = None,
) -> None:
    origin = str(path)
    try:
        if not path.is_file():
            return
        size = path.stat().st_size
        if size > _MAX_CONFIG_BYTES:
            collector.problems.append(
                f"{origin}: larger than {_MAX_CONFIG_BYTES} bytes; not read"
            )
            return
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        collector.problems.append(f"{origin}: cannot read ({exc.__class__.__name__})")
        return
    parsed = parse_hooks_text(text, source=source, origin=origin)
    if approved is not None:
        for spec in parsed.specs:
            if hook_hash(spec) in approved:
                collector.specs.append(spec)
            else:
                word = spec.argv[0] if spec.argv else "?"
                collector.problems.append(
                    f"{origin}: {spec.event} hook not approved yet (runs {word}); "
                    "/hooks shows what changed, /hooks approve accepts it"
                )
    else:
        collector.specs.extend(parsed.specs)
    collector.problems.extend(parsed.problems)


def parse_hooks_text(text: str, *, source: str, origin: str) -> HookSet:
    """Parse one hooks file's text. Bad entries become problems; good ones still load."""
    own = _Collector()
    try:
        data = yaml.safe_load(text) if text.strip() else None
    except yaml.YAMLError as exc:
        own.problems.append(f"{origin}: not valid YAML ({type(exc).__name__})")
        return _freeze(own)
    if data is None:
        return _freeze(own)
    if not isinstance(data, dict):
        own.problems.append(f"{origin}: top level must be a mapping")
        return _freeze(own)
    table = data.get("hooks", {})
    if table is None:
        table = {}
    if not isinstance(table, dict):
        own.problems.append(f"{origin}: 'hooks' must be a mapping of event names")
        return _freeze(own)
    for event, rows in table.items():
        if event not in EVENTS:
            own.problems.append(
                f"{origin}: unknown event {event!r} (known: {', '.join(EVENTS)})"
            )
            continue
        if not isinstance(rows, list):
            own.problems.append(f"{origin}: {event} must be a list of hooks")
            continue
        for index, row in enumerate(rows):
            spec = _parse_row(
                event, row, source=source, origin=f"{origin}: {event}[{index}]"
            )
            if isinstance(spec, str):
                own.problems.append(spec)
            else:
                own.specs.append(spec)
    return _freeze(own)


def _freeze(collector: _Collector) -> HookSet:
    return HookSet(tuple(collector.specs), tuple(collector.problems))


def _parse_row(event: str, row: Any, *, source: str, origin: str) -> HookSpec | str:
    if not isinstance(row, dict):
        return f"{origin}: a hook must be a mapping"
    unknown = sorted(str(key) for key in row if key not in _KNOWN_KEYS)
    if unknown:
        return f"{origin}: unknown key(s) {', '.join(unknown)}"
    argv = _parse_argv(row.get("command"))
    if argv is None:
        return f"{origin}: command must be a non-empty list of strings (no shell)"
    matcher, matcher_problem = _parse_matcher(row.get("matcher"))
    if matcher_problem:
        return f"{origin}: {matcher_problem}"
    timeout = _parse_timeout(row.get("timeout"))
    if timeout is None:
        return f"{origin}: timeout must be a number of seconds from 1 to {MAX_TIMEOUT_S:.0f}"
    on_failure = row.get("on_failure", "allow")
    if on_failure not in ON_FAILURE_VALUES:
        return f"{origin}: on_failure must be allow or block"
    if matcher is not None and event not in TOOL_EVENTS:
        matcher = None  # matchers select tools; other events have no tool to select
    return HookSpec(
        event=event,
        argv=argv,
        matcher=matcher,
        timeout_s=timeout,
        on_failure=str(on_failure),
        source=source,
        origin=origin,
    )


def _parse_argv(raw: object) -> tuple[str, ...] | None:
    if not isinstance(raw, list) or not raw:
        return None
    parts: list[str] = []
    for part in raw:
        if not isinstance(part, str) or not part or "\x00" in part:
            return None
        parts.append(part)
    return tuple(parts)


def _parse_matcher(raw: object) -> tuple[str | tuple[str, ...] | None, str]:
    """(matcher, problem). A regex matched against the whole tool name, a list of exact names, or None for all."""
    if raw is None or raw == "" or raw == "*":
        return None, ""
    if isinstance(raw, str):
        try:
            re.compile(raw)
        except re.error as exc:
            return None, f"invalid matcher regex {raw!r} ({exc.msg})"
        return raw, ""
    if (
        isinstance(raw, list)
        and raw
        and all(isinstance(name, str) and name for name in raw)
    ):
        return tuple(raw), ""
    return None, "matcher must be a regex string or a non-empty list of tool names"


def _parse_timeout(raw: object) -> float | None:
    if raw is None:
        return DEFAULT_TIMEOUT_S
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    value = float(raw)
    if (
        not 1.0 <= value <= MAX_TIMEOUT_S
    ):  # also rejects NaN, which compares false to everything
        return None
    return value
