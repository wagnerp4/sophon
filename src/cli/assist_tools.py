from __future__ import annotations

from pathlib import Path
from typing import Any

from cli.code_assist import (
    FileEdit,
    apply_changeset_to_disk,
    apply_old_new,
    current_file_text,
    display_path,
    editor_tools_enabled,
    ensure_assist,
    notify_assist_ui,
    resolve_assist_path,
    truncate_text,
    unified_diff_text,
    unsaved_text,
)
from cli.file_kinds import IMAGE, SOURCE_KINDS, document_kind, not_text, read_document
from cli.pdf_text import MAX_CHARS, page_number
from cli.pictures import read_pdf_for, show_image
from cli.session_io import active_io
from cli.text_parts import text_part

EDITOR_READ = "editor_read"
EDITOR_PROPOSE = "editor_propose_edit"
EDITOR_STATUS = "editor_status"

EDITOR_TOOL_NAMES = frozenset({EDITOR_READ, EDITOR_PROPOSE, EDITOR_STATUS})

EDITOR_READ_TOOL: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": EDITOR_READ,
        "description": (
            "Read a text file, a PDF, a Word, Excel or PowerPoint file (.docx, .xlsx, .pptx), "
            "a notebook (.ipynb), a web page (.html) or an e-book (.epub). "
            "If you can see images, it also shows you image files and the scanned pages of a PDF. "
            "Documents come back as their text. A long file comes in parts: ask for the next with page. "
            "A text file is read as the editor sees it: the open buffer when that "
            "file is open, then any pending proposal, then disk. Empty path reads the open file."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Absolute or workspace-relative file path. Empty = open editor file.",
                },
                "page": {
                    "type": "integer",
                    "description": "For a long file: the page or part to start at. Default 1.",
                },
                "raw": {
                    "type": "boolean",
                    "description": (
                        "For a notebook or a web page: its source instead of its text. "
                        "Needed before an edit."
                    ),
                },
                "picture": {
                    "type": "boolean",
                    "description": (
                        "For a PDF: show the page itself instead of its text, "
                        "for a chart, a drawing or a layout."
                    ),
                },
            },
            "additionalProperties": False,
        },
    },
}

EDITOR_PROPOSE_TOOL: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": EDITOR_PROPOSE,
        "description": (
            "Propose an edit without writing disk. The user reviews it in the editor Review tab "
            "(Accept all / Decline all). Prefer unique old_string/new_string replacements. "
            "Use content for a full-file replacement or a new file."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "File to edit. Empty = the open editor file.",
                },
                "old_string": {
                    "type": "string",
                    "description": "Exact text to replace. Must match once in the current file.",
                },
                "new_string": {
                    "type": "string",
                    "description": "Replacement for old_string.",
                },
                "content": {
                    "type": "string",
                    "description": "Full file contents after the edit. Use for new files or whole-file rewrites.",
                },
                "description": {
                    "type": "string",
                    "description": "Short summary of the change.",
                },
            },
            "additionalProperties": False,
        },
    },
}

EDITOR_STATUS_TOOL: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": EDITOR_STATUS,
        "description": "List pending (affected) files and accepted (edited) files for this assist session.",
        "parameters": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
}

EDITOR_TOOL_SYSTEM_HINT = (
    "You can propose file edits with editor_read, editor_propose_edit, and editor_status. "
    "Proposals stay pending until the user Accepts them in the editor Review tab. "
    "Paths outside the workspace require a harness permission prompt. "
    "Do not use shell_exec to write source files when these tools are available. "
    "Prefer unique old_string/new_string replacements. Use content for new files or full rewrites."
)

# Where the user is asked about each edit at once (ChatIo.asks_for_edits).
EDITOR_TOOL_ASK_HINT = (
    "You change files with editor_propose_edit: the user sees the diff at once, and when they agree "
    "the file is written before the tool returns. The result says whether it was applied. "
    "Read a file with editor_read before you edit it, and make one small edit at a time. "
    "Do not use shell_exec to write source files when these tools are available. "
    "Prefer unique old_string/new_string replacements. Use content for new files or full rewrites."
)

EDITOR_PROPOSE_ASKED = (
    "Edit a file. The user sees the diff at once, and when they agree the file is written before "
    "this returns. Prefer unique old_string/new_string replacements. "
    "Use content for a full-file replacement or a new file."
)


def editor_tool_hint() -> str:
    """What the model is told about edits, for the view of this turn."""
    return EDITOR_TOOL_ASK_HINT if active_io().asks_for_edits else EDITOR_TOOL_SYSTEM_HINT


def editor_chat_tools() -> list[dict[str, Any]]:
    if not editor_tools_enabled():
        return []
    propose = EDITOR_PROPOSE_TOOL
    if active_io().asks_for_edits:
        function = {**propose["function"], "description": EDITOR_PROPOSE_ASKED}
        propose = {**propose, "function": function}
    return [EDITOR_READ_TOOL, propose, EDITOR_STATUS_TOOL]


def execute_editor_tool(state: object, name: str, arguments: dict[str, Any]) -> str:
    if name == EDITOR_READ:
        return _execute_read(state, arguments)
    if name == EDITOR_PROPOSE:
        return _execute_propose(state, arguments)
    if name == EDITOR_STATUS:
        return _execute_status(state)
    return f"error: unknown editor tool {name!r}"


def accept_pending_edits(state: object) -> str:
    controller = ensure_assist(state)
    changeset = controller.accept_pending()
    if changeset is None:
        return "no pending edits"
    errors = apply_changeset_to_disk(changeset, direction="after")
    notify_assist_ui(state)
    root = _workspace(state)
    cards = _review_card_lines(changeset, root, "Accepted")
    body = "accepted:\n" + changeset.summary(root)
    if errors:
        return cards + "\n" + body + "\nwrite errors:\n" + "\n".join(errors)
    return cards + "\n" + body


def decline_pending_edits(state: object) -> str:
    controller = ensure_assist(state)
    changeset = controller.decline_pending()
    if changeset is None:
        return "no pending edits"
    notify_assist_ui(state)
    return "declined:\n" + changeset.summary(_workspace(state))


def undo_accepted_edits(state: object) -> str:
    controller = ensure_assist(state)
    changeset = controller.undo_accepted()
    if changeset is None:
        return "nothing to undo"
    errors = apply_changeset_to_disk(changeset, direction="before")
    notify_assist_ui(state)
    cards = _review_card_lines(changeset, _workspace(state), "Undid")
    body = "undid:\n" + changeset.summary(_workspace(state))
    if errors:
        return cards + "\n" + body + "\nwrite errors:\n" + "\n".join(errors)
    return cards + "\n" + body


def redo_accepted_edits(state: object) -> str:
    controller = ensure_assist(state)
    changeset = controller.redo_accepted()
    if changeset is None:
        return "nothing to redo"
    errors = apply_changeset_to_disk(changeset, direction="after")
    notify_assist_ui(state)
    cards = _review_card_lines(changeset, _workspace(state), "Redid")
    body = "redid:\n" + changeset.summary(_workspace(state))
    if errors:
        return cards + "\n" + body + "\nwrite errors:\n" + "\n".join(errors)
    return cards + "\n" + body


def _review_card_lines(changeset: object, root: object, verb: str) -> str:
    from cli.dev_cards import format_review_line, line_delta

    lines: list[str] = []
    edits = changeset.file_list()
    for edit in edits:
        added, removed = line_delta(edit.before, edit.after)
        label = display_path(edit.path, root)
        lines.append(format_review_line(verb, label, added, removed))
    return "\n".join(lines)


def _workspace(state: object):
    workspace = getattr(state, "editor_workspace", None)
    if workspace is not None:
        return workspace
    return getattr(state, "project_root", None)


def _execute_read(state: object, arguments: dict[str, Any]) -> str:
    try:
        path = resolve_assist_path(state, str(arguments.get("path") or ""))
        kind = document_kind(path)
        if kind == "PDF":
            page = page_number(arguments.get("page"))
            return truncate_text(read_pdf_for(state, path, page, _yes(arguments.get("picture"))))
        if kind and not (kind in SOURCE_KINDS and _yes(arguments.get("raw"))):
            text = unsaved_text(state, path) if kind in SOURCE_KINDS else None
            return truncate_text(read_document(path, kind, arguments.get("page"), text))
        if what := not_text(path):
            if what == IMAGE:
                return show_image(state, path, page_number(arguments.get("page")))
            return f"error: {path} is {what}, so it cannot be read as text"
        text = current_file_text(state, path)
        number = page_number(arguments.get("page"))
        # A very long path in the header must not push the end of the part over the cap.
        room = max(1_000, MAX_CHARS - max(0, len(str(path)) - 500))
        part = text_part(text, number, room)
    except (OSError, ValueError) as exc:
        return f"error: {exc}"
    pending = ensure_assist(state).pending_edit(path)
    about = f"{'pending proposal' if pending is not None else 'editor/disk'}, {len(text)} chars"
    if number == 1 and not part.more:
        return truncate_text(f"{path} ({about})\n{text}")
    raw = " and raw=true" if kind else ""
    lines = f"lines {part.first_line} to {part.last_line} of {part.lines}"
    body, after = part.text, ""
    if part.more:
        ends = body.endswith("\n")
        body = body if ends else f"{body}\n"
        what = "more" if ends else f"the rest of line {part.last_line}"
        after = f"({what} follows: call editor_read again with page={number + 1}{raw})"
    return truncate_text(f"{path} ({about}, part {number}, {lines})\n{body}{after}")


def _yes(value: object) -> bool:
    return str(value).strip().lower() in ("true", "1", "yes")


def _execute_propose(state: object, arguments: dict[str, Any]) -> str:
    try:
        path = resolve_assist_path(state, str(arguments.get("path") or ""))
        kind = document_kind(path)
        if kind and kind not in SOURCE_KINDS:
            article = "an" if kind[0] in "AEIOU" else "a"
            return f"error: {path} is {article} {kind} file. It can be read, but not edited as text."
        if what := not_text(path):
            return f"error: {path} is {what}, so it cannot be edited as text"
        current = current_file_text(state, path)
    except (OSError, ValueError) as exc:
        return f"error: {exc}"
    description = str(arguments.get("description") or "").strip()
    if "content" in arguments and arguments.get("content") is not None:
        after = str(arguments.get("content"))
    else:
        old_string = str(arguments.get("old_string") or "")
        new_string = str(arguments.get("new_string") or "")
        if not old_string:
            if current:
                return "error: provide old_string/new_string or content"
            after = new_string
        else:
            try:
                after = apply_old_new(current, old_string, new_string)
            except ValueError as exc:
                hint = ". Read its source with raw=true first" if kind else ""
                return f"error: {exc}{hint}"
    if current == after:
        return f"no change: {path}"
    # TODO: apply unified_diff arguments from the model
    edit = FileEdit(path=path, before=current, after=after, description=description)
    stored = ensure_assist(state).add_edit(edit)
    notify_assist_ui(state)
    root = _workspace(state)
    label = display_path(stored.path, root)
    if stored.before == stored.after:
        return f"cleared pending edit for {label}"
    if active_io().asks_for_edits:
        from cli.edit_approval import settle_edit

        return settle_edit(state, stored, Path(root) if root is not None else None)
    diff = truncate_text(unified_diff_text(stored.path, stored.before, stored.after, root), 4_000)
    return (
        f"pending {stored.kind} {label} {stored.stats}\n"
        f"{diff}\n"
        "Queued for Review. The user must Accept all or Decline all."
    )


def _execute_status(state: object) -> str:
    return ensure_assist(state).status_text(_workspace(state))
