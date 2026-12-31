"""The static UI files the server may send. Only the names listed here are ever read."""

from __future__ import annotations

from pathlib import Path

STATIC_DIR = Path(__file__).resolve().parent / "static"

# Request path -> (file under static/, content type). Anything else is a 404, never a path join.
_HTML = "text/html; charset=utf-8"
_CSS = "text/css; charset=utf-8"
_JS = "text/javascript; charset=utf-8"
_ASSETS: dict[str, tuple[str, str]] = {
    "/": ("index.html", _HTML),
    # The app window shows this until a project is chosen: it starts no chat.
    "/blank.html": ("blank.html", _HTML),
    "/app.css": ("app.css", _CSS),
    "/js/app.js": ("js/app.js", _JS),
    "/js/api.js": ("js/api.js", _JS),
    "/js/attach.js": ("js/attach.js", _JS),
    "/js/chats.js": ("js/chats.js", _JS),
    "/js/city.js": ("js/city.js", _JS),
    "/js/commands.js": ("js/commands.js", _JS),
    "/js/controls.js": ("js/controls.js", _JS),
    "/js/details.js": ("js/details.js", _JS),
    "/js/edit.js": ("js/edit.js", _JS),
    "/js/file.js": ("js/file.js", _JS),
    "/js/find.js": ("js/find.js", _JS),
    "/js/impact.js": ("js/impact.js", _JS),
    "/js/folders.js": ("js/folders.js", _JS),
    "/js/improve.js": ("js/improve.js", _JS),
    "/js/inside.js": ("js/inside.js", _JS),
    "/js/dictate.js": ("js/dictate.js", _JS),
    "/js/loudness.js": ("js/loudness.js", _JS),
    "/js/speak.js": ("js/speak.js", _JS),
    "/js/talk.js": ("js/talk.js", _JS),
    "/js/tell.js": ("js/tell.js", _JS),
    "/js/map.js": ("js/map.js", _JS),
    "/js/markdown.js": ("js/markdown.js", _JS),
    "/js/mentions.js": ("js/mentions.js", _JS),
    "/js/model.js": ("js/model.js", _JS),
    "/js/queue.js": ("js/queue.js", _JS),
    "/js/render.js": ("js/render.js", _JS),
    "/js/review.js": ("js/review.js", _JS),
    "/js/settings.js": ("js/settings.js", _JS),
    "/js/stage.js": ("js/stage.js", _JS),
    "/js/steps.js": ("js/steps.js", _JS),
    "/js/work.js": ("js/work.js", _JS),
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
