"""Bound the saved full shell output under .sophon/tool-output/ by age and total size."""

from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass
from pathlib import Path

MAX_AGE_DAYS_ENV = "SOPHON_TOOL_OUTPUT_MAX_AGE_DAYS"
MAX_TOTAL_MB_ENV = "SOPHON_TOOL_OUTPUT_MAX_MB"
DEFAULT_MAX_AGE_DAYS = 14.0
DEFAULT_MAX_TOTAL_MB = 200.0
_SECONDS_PER_DAY = 86_400.0
_BYTES_PER_MB = 1024 * 1024

_log = logging.getLogger(__name__)

# Full outputs this process wrote. Pruning never removes them: the chat may still
# quote their paths, even when they are older or push the folder over the cap.
_session_outputs: set[Path] = set()


def remember_session_output(path: Path) -> None:
    """Record a full output this process just wrote, so pruning leaves it alone."""
    _session_outputs.add(path.resolve())


def _float_setting(name: str, default: float) -> float | None:
    """Setting from the environment: unset or invalid gives the default; 0 turns the limit off."""
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        _log.warning("%s=%r is not a number; using %s", name, raw, default)
        return default
    if value < 0:
        _log.warning("%s=%r is negative; using %s", name, raw, default)
        return default
    return value or None


def max_age_days() -> float | None:
    """Oldest age kept, in days, or None when age pruning is off (SOPHON_TOOL_OUTPUT_MAX_AGE_DAYS=0)."""
    return _float_setting(MAX_AGE_DAYS_ENV, DEFAULT_MAX_AGE_DAYS)


def max_total_bytes() -> int | None:
    """Total size kept in bytes, or None when the size cap is off (SOPHON_TOOL_OUTPUT_MAX_MB=0)."""
    megabytes = _float_setting(MAX_TOTAL_MB_ENV, DEFAULT_MAX_TOTAL_MB)
    return None if megabytes is None else int(megabytes * _BYTES_PER_MB)


@dataclass(frozen=True)
class PruneReport:
    """What one prune pass removed."""

    removed: tuple[Path, ...] = ()
    freed_bytes: int = 0


@dataclass(frozen=True)
class _Saved:
    path: Path
    mtime: float
    size: int


def _saved_outputs(directory: Path) -> list[_Saved]:
    entries: list[_Saved] = []
    for path in directory.glob("shell-*.txt"):
        try:
            info = path.stat()
        except FileNotFoundError:
            continue  # removed by another process since the listing
        except OSError as exc:
            _log.warning("cannot stat saved output %s: %s", path, exc)
            continue
        entries.append(_Saved(path=path, mtime=info.st_mtime, size=info.st_size))
    return sorted(entries, key=lambda entry: entry.mtime)


def _delete(entry: _Saved) -> bool:
    try:
        entry.path.unlink()
    except FileNotFoundError:
        return False
    except OSError as exc:
        _log.warning("cannot prune saved output %s: %s", entry.path, exc)
        return False
    return True


def prune_tool_output(
    directory: Path,
    *,
    max_age_days: float | None,
    max_total_bytes: int | None,
    now: float | None = None,
) -> PruneReport:
    """Delete old and surplus shell-*.txt files in directory; files this process wrote are kept.

    Age goes first: files older than max_age_days are removed. Then the oldest removable
    files go until the folder is within max_total_bytes. None turns a limit off.
    """
    if not directory.is_dir():
        return PruneReport()
    clock = time.time() if now is None else now
    protected = {path.resolve() for path in _session_outputs}
    entries = _saved_outputs(directory)
    removed: list[Path] = []
    freed = 0

    survivors: list[_Saved] = []
    for entry in entries:
        too_old = (
            max_age_days is not None
            and clock - entry.mtime > max_age_days * _SECONDS_PER_DAY
        )
        if too_old and entry.path.resolve() not in protected and _delete(entry):
            removed.append(entry.path)
            freed += entry.size
        else:
            survivors.append(entry)

    if max_total_bytes is not None:
        total = sum(entry.size for entry in survivors)
        for entry in survivors:  # oldest first
            if total <= max_total_bytes:
                break
            if entry.path.resolve() in protected or not _delete(entry):
                continue
            removed.append(entry.path)
            freed += entry.size
            total -= entry.size

    return PruneReport(removed=tuple(removed), freed_bytes=freed)
