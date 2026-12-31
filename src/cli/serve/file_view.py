"""One file of the project, for the user to look at in the app. Nothing here changes a file.

The name can come from what a model wrote, so it only ever leads to a file inside the project.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

PART_CHARS = 60_000
_MAX_NAME_CHARS = 1_000
_MORE = re.compile(
    r"\n\((?:more|the rest)[^\n]*call editor_read again with page=(\d+)[^\n]*\)\Z"
)
_FOR_THE_MODEL = re.compile(
    r"\A([^\n]*\n)\(made from the file[^\n]*\)\n"
)  # the second line


class NoView(ValueError):
    """The file cannot be shown; the text says why."""


def _place(root: Path, name: str, find: Callable[[str], list[str]]) -> Path:
    """The file that a name means: a path from the top of the project, a whole path, or the end of
    a path that only one file has. find(end) names the project's files with that end."""
    if not name or len(name) > _MAX_NAME_CHARS or not name.isprintable():
        raise NoView("This is not the name of a file.")
    top = root.resolve()
    path = top / name
    if not path.is_file() and not name.startswith("/"):
        ends = find(name.removeprefix("./"))
        if len(ends) > 1:
            raise NoView(
                f"{len(ends)} files of this project have this name: {', '.join(ends[:4])}"
            )
        path = top / ends[0] if ends else path
    path = path.resolve()
    if not path.is_relative_to(top):
        raise NoView("This file is not in the project, so it is not shown here.")
    if not path.is_file():
        raise NoView("This file is not here. It may have been moved or deleted.")
    known = (
        path.name.lower()
    )  # a disk that does not tell .ENV from .env opens the same file
    if known.startswith(".env") and known != ".env.example":
        raise NoView("This file can hold secrets, so it is not shown.")
    return path


def _picture(path: Path, data: bytes) -> str:
    from cli import image_copy
    from cli.pdf_text import run_parser

    script = Path(image_copy.__file__)
    return str(run_parser(script, data, 1, "image", image_copy.is_answer)["picture"])


def _source(data: bytes, part: int, line: int) -> dict[str, Any]:
    from cli.host.event_log import redact_text
    from cli.text_parts import part_with, text_part

    text = redact_text(data.decode("utf-8-sig", "replace"))
    part = part_with(text, line, PART_CHARS) if line else part
    found = text_part(text, part, PART_CHARS)
    return {
        "kind": "text",
        "part": part,
        "text": found.text,
        "line": found.first_line,
        "lines": found.lines,
        "next": part + 1 if found.more else None,
    }


def _document(path: Path, kind: str, part: int) -> dict[str, Any]:
    from cli.file_kinds import read_document
    from cli.host.event_log import redact_text

    text = _FOR_THE_MODEL.sub(r"\1", read_document(path, kind, part))
    after = _MORE.search(text)
    text = redact_text(text[: after.start()] if after else text)
    return {"kind": "document", "text": text, "next": int(after[1]) if after else None}


def view_file(
    root: Path, name: str, part: int, find: Callable[[str], list[str]], line: int = 0
) -> dict[str, Any]:
    """What the page shows of a file: {path, kind, ...}. kind is text, with the number of its first
    line; document, for the text of one; or image, with a JPEG copy in base64. part: from 1; next is
    the number of the one that follows, or None. line: of a text, asks for the part that has it. For find see _place. Raises NoView."""
    from cli.file_kinds import IMAGE, SOURCE_KINDS, document_kind, not_text
    from cli.office_text import file_bytes

    try:
        path = _place(root, name, find)
        shown = {"path": path.relative_to(root.resolve()).as_posix(), "part": part}
        kind = document_kind(path)
        if kind and kind != "HTML":
            return {**shown, **_document(path, kind, part)}
        what = None if kind in SOURCE_KINDS else not_text(path)
        if what == IMAGE:
            return {
                **shown,
                "kind": "image",
                "next": None,
                "picture": _picture(path, file_bytes(path)),
            }
        if what is not None:
            raise NoView(f"This is {what}, so there is no text to show.")
        return {**shown, **_source(file_bytes(path), part, line)}
    except NoView:
        raise
    except (OSError, ValueError, RuntimeError) as exc:
        reason = exc.strerror if isinstance(exc, OSError) and exc.strerror else str(exc)
        raise NoView(f"This file cannot be shown: {reason}") from exc
