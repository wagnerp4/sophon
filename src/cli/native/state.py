"""Per-user state for the native window: its size and position, and the single-instance locks."""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

DEFAULT_SIZE = (1280, 860)
MIN_SIZE = (900, 600)
_MAX_SIZE = 10000
_MAX_POSITION = 100000

log = logging.getLogger(__name__)

# The window reports moves and resizes from several threads at once.
_save_lock = threading.Lock()


@dataclass(frozen=True)
class WindowGeometry:
    """Window size, and position when one is known. Values are on-screen-sized integers."""

    width: int = DEFAULT_SIZE[0]
    height: int = DEFAULT_SIZE[1]
    x: int | None = None
    y: int | None = None

    def to_json(self) -> dict[str, Any]:
        return {"width": self.width, "height": self.height, "x": self.x, "y": self.y}


def native_state_dir() -> Path:
    """The folder for window state and locks: ~/.sophon/native on every OS."""
    return Path.home() / ".sophon" / "native"


def load_geometry(path: Path) -> WindowGeometry:
    """The saved geometry, or the default. A missing or damaged file is logged and ignored."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return WindowGeometry()
    except (OSError, ValueError, RecursionError) as exc:
        log.warning("ignoring window state in %s: %s", path, exc)
        return WindowGeometry()
    geometry = _geometry_from_json(raw)
    if geometry is None:
        log.warning("ignoring window state in %s: values out of range", path)
        return WindowGeometry()
    return geometry


def _geometry_from_json(raw: object) -> WindowGeometry | None:
    if not isinstance(raw, dict):
        return None
    # Earlier versions saved the fractional points that macOS reports.
    width, height, x, y = (
        round(value) if isinstance(value, float) and math.isfinite(value) else value
        for value in (raw.get(name) for name in ("width", "height", "x", "y"))
    )
    if not _is_int_in(width, MIN_SIZE[0], _MAX_SIZE) or not _is_int_in(
        height, MIN_SIZE[1], _MAX_SIZE
    ):
        return None
    if x is None and y is None:
        return WindowGeometry(width, height)
    if not (
        _is_int_in(x, -_MAX_POSITION, _MAX_POSITION)
        and _is_int_in(y, -_MAX_POSITION, _MAX_POSITION)
    ):
        return None
    return WindowGeometry(width, height, x, y)


def _is_int_in(value: object, low: int, high: int) -> bool:
    return (
        isinstance(value, int) and not isinstance(value, bool) and low <= value <= high
    )


def save_geometry(path: Path, geometry: WindowGeometry) -> None:
    """Write the geometry atomically, so a crash never leaves a half-written file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    # Two windows are two processes, so each needs a temporary file of its own.
    temporary = path.with_suffix(f".{os.getpid()}.tmp")
    with _save_lock:
        try:
            temporary.write_text(json.dumps(geometry.to_json()), encoding="utf-8")
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def lock_path_for(project_root: Path, state_dir: Path) -> Path:
    """One lock file per project folder, so a second window for the same project is refused."""
    digest = hashlib.sha256(str(project_root).encode("utf-8")).hexdigest()[:16]
    return state_dir / "locks" / f"{digest}.lock"
