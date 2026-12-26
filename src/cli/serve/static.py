"""The static UI files the server may send. Only the names listed here are ever read."""

from __future__ import annotations

from pathlib import Path

STATIC_DIR = Path(__file__).resolve().parent / "static"

# Request path -> (file under static/, content type). Anything else is a 404, never a path join.
_ASSETS: dict[str, tuple[str, str]] = {
    "/": ("index.html", "text/html; charset=utf-8"),
}


def read_asset(path: str) -> tuple[bytes, str] | None:
    """The bytes and content type of an allowed static file, or None."""
    entry = _ASSETS.get(path)
    if entry is None:
        return None
    name, content_type = entry
    file_path = STATIC_DIR / name
    if not file_path.is_file():
        return None
    return file_path.read_bytes(), content_type
