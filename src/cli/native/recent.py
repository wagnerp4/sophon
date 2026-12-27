"""The projects a double-clicked Sophon opens: the most recent one first, and only folders that exist."""

from __future__ import annotations

import json
import logging
from pathlib import Path

MAX_RECENT = 8

log = logging.getLogger(__name__)


def load_recent(path: Path) -> list[Path]:
    """The remembered project folders that still exist, most recent first. A damaged file is ignored."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    except (OSError, ValueError, RecursionError) as exc:
        log.warning("ignoring recent projects in %s: %s", path, exc)
        return []
    if not isinstance(raw, list):
        log.warning("ignoring recent projects in %s: not a list", path)
        return []
    folders = [Path(entry) for entry in raw if isinstance(entry, str)]
    return [folder for folder in folders if _is_folder(folder)]


def _is_folder(path: Path) -> bool:
    try:
        return path.is_dir()
    except (OSError, ValueError):
        return False  # no permission, or a name that cannot be


def remember(path: Path, folder: Path) -> None:
    """Put this folder first in the list, keep the others, and write the list atomically."""
    current = [item for item in load_recent(path) if item != folder]
    updated = [str(folder), *(str(item) for item in current)][:MAX_RECENT]
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(updated, indent=2), encoding="utf-8")
    temporary.replace(path)
