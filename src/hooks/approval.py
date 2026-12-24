"""Approval record for project hooks (HOOK-5): which hooks of a repo the human has accepted.

Trusting a repo (/rules trust) lets its hook file load. Each hook in that file still runs only when
its content hash (hooks.config.hook_hash) is recorded here for the repo. A hook the human has not
accepted is skipped and reported; its approved neighbours keep running. The record is a file under
the user's home, never in the repo, and the model cannot write it (harness.policy.user_policy_paths).

Pure: no cli imports. The chat command and sophon-cli that record an approval live in cli.
"""

from __future__ import annotations

import difflib
import json
import os
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from harness.policy import APPROVALS_FILE, HARNESS_DIRNAME
from hooks.config import SOURCE_PROJECT, hook_hash, parse_hooks_text, project_hooks_path

APPROVALS_FILENAME = APPROVALS_FILE
_MAX_RECORD_BYTES = 8 * 1024 * 1024
_VERSION = 1


@dataclass(frozen=True)
class Approval:
    """What the human accepted for one repo: the hashes, and the file text they were read from."""

    hashes: frozenset[str]
    snapshot: str
    approved_at: str


@dataclass(frozen=True)
class ApprovalRecord:
    approvals: dict[str, Approval]
    problem: str = (
        ""  # set when the file exists but cannot be used; nothing is approved then
    )


def approvals_path() -> Path:
    """The approval record under the user's home. Resolved at call time (HOME)."""
    return Path.home() / HARNESS_DIRNAME / APPROVALS_FILENAME


def repo_key(root: Path | str) -> str:
    """The record's key for a repo: its resolved, case-normalised path."""
    try:
        resolved = Path(root).resolve()
    except (OSError, RuntimeError):
        resolved = Path(root).absolute()
    return os.path.normcase(str(resolved))


def read_record() -> ApprovalRecord:
    """Every approval on record. A missing file is an empty record; an unusable one approves nothing."""
    path = approvals_path()
    try:
        with open(path, "rb") as handle:
            data = handle.read(_MAX_RECORD_BYTES + 1)
    except FileNotFoundError:
        return ApprovalRecord({})
    except OSError as exc:
        return ApprovalRecord({}, f"{path}: cannot read ({exc.__class__.__name__})")
    if len(data) > _MAX_RECORD_BYTES:
        return ApprovalRecord({}, f"{path}: larger than {_MAX_RECORD_BYTES} bytes")
    try:
        loaded = json.loads(data.decode("utf-8"))
        repos = loaded["repos"]
        if not isinstance(repos, dict):
            raise TypeError("repos must be an object")
        approvals = {
            str(key): Approval(
                hashes=frozenset(str(item) for item in value["hashes"]),
                snapshot=str(value["snapshot"]),
                approved_at=str(value.get("approved_at", "")),
            )
            for key, value in repos.items()
        }
    except (
        UnicodeDecodeError,
        json.JSONDecodeError,
        KeyError,
        TypeError,
        ValueError,
        AttributeError,
    ):
        return ApprovalRecord({}, f"{path}: not a hook approval record")
    return ApprovalRecord(approvals)


def approved_hashes(project_root: Path | str) -> frozenset[str]:
    """The hashes the human has accepted for this repo. Empty when there is no record or it is unusable."""
    record = read_record()
    if record.problem:
        return frozenset()
    entry = record.approvals.get(repo_key(project_root))
    return entry.hashes if entry is not None else frozenset()


def record_approval(project_root: Path, current_text: str) -> str:
    """Accept the repo's project hooks as they are in current_text: their hashes, and the text.

    Returns "" on success, else the reason nothing was written. An unusable record is not
    overwritten, since that would drop the approvals of other repos.
    """
    record = read_record()
    if record.problem:
        return f"{record.problem}; fix or remove it before approving (not overwritten)"
    origin = str(project_hooks_path(Path(project_root)))
    specs = parse_hooks_text(current_text, source=SOURCE_PROJECT, origin=origin).specs
    approvals = dict(record.approvals)
    approvals[repo_key(project_root)] = Approval(
        hashes=frozenset(hook_hash(spec) for spec in specs),
        snapshot=current_text,
        approved_at=datetime.now(UTC).isoformat(timespec="seconds"),
    )
    payload = {
        "version": _VERSION,
        "repos": {
            key: {
                "hashes": sorted(value.hashes),
                "snapshot": value.snapshot,
                "approved_at": value.approved_at,
            }
            for key, value in sorted(approvals.items())
        },
    }
    return _write_atomically(
        approvals_path(), json.dumps(payload, indent=2, ensure_ascii=False)
    )


def snapshot_diff(project_root: Path | str, current_text: str) -> str:
    """Unified diff from the file the human last approved to the file now. "" when they match or
    nothing was approved for this repo."""
    entry = read_record().approvals.get(repo_key(project_root))
    if entry is None or entry.snapshot == current_text:
        return ""
    return "".join(
        difflib.unified_diff(
            entry.snapshot.splitlines(keepends=True),
            current_text.splitlines(keepends=True),
            fromfile="approved",
            tofile="current",
        )
    )


def read_project_hooks_text(project_root: Path | str) -> str:
    """The repo's project hook file as text, "" when there is none or it cannot be read."""
    path = project_hooks_path(Path(project_root))
    try:
        return path.read_text(encoding="utf-8") if path.is_file() else ""
    except (OSError, UnicodeDecodeError):
        return ""


def _write_atomically(path: Path, text: str) -> str:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(
            dir=path.parent, prefix=".hook-approvals.", suffix=".tmp"
        )
    except OSError as exc:
        return f"could not write {path}: {exc.strerror or exc}"
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text + "\n")
        os.replace(tmp, path)
    except OSError as exc:
        try:
            os.unlink(tmp)
        except OSError:
            pass  # the temp file is already gone; report the original error
        return f"could not write {path}: {exc.strerror or exc}"
    return ""
