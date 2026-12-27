"""Ask the user about a proposed edit at once, and write it when they agree.

For the views that answer approvals by id (the app, the browser, an ACP client). The terminal keeps
its review queue. Nothing is written without an answer, and never over a file that changed since the
edit was made.
"""

from __future__ import annotations

import difflib
from pathlib import Path

from cli.code_assist import (
    FileEdit,
    apply_changeset_to_disk,
    display_path,
    ensure_assist,
)
from harness.approval import DECISION_ONCE, RISK_HIGH, RISK_UNDOABLE, PermissionRequest

# The name of the question, not of a tool: the tool is editor_propose_edit.
APPLY_EDIT = "apply_edit"


class EditRefused(Exception):
    """The edit cannot be written. The text says why; the file is as it was."""


def settle_edit(state: object, edit: FileEdit, root: Path | None) -> str:
    """Ask about the pending edit and write it or drop it. Returns what the model is told."""
    from cli.approval_registry import summary_cut
    from cli.chat import _ask_permission

    controller = ensure_assist(state)
    label = display_path(edit.path, root)
    inside = root is not None and edit.path.is_relative_to(root.resolve())
    request = PermissionRequest(
        tool=APPLY_EDIT,
        summary=_diff(edit, label),
        persist_rules=[],
        cwd=str(root or ""),
        workspace=str(root or ""),
        reason=edit.description,
        risk=RISK_UNDOABLE if inside else RISK_HIGH,
        in_project=inside,
    )
    if summary_cut(request):
        controller.decline_pending()
        return f"error: this edit of {label} is too long to show to the user. Nothing was changed. Propose it in smaller parts."
    decision = "deny"
    try:
        decision = _ask_permission(request)
        if decision != DECISION_ONCE:
            return f"error: the user declined this edit. {label} was not changed."
        ending = _line_ending(edit)
    except EditRefused as exc:
        decision = "deny"
        return f"error: {label} was not changed: {exc}"
    finally:
        changeset = (
            controller.accept_pending()
            if decision == DECISION_ONCE
            else controller.decline_pending()
        )
    errors = apply_changeset_to_disk(changeset, direction="after", newline=ending)
    if errors:
        return "error: the edit could not be written: " + "; ".join(errors)
    done = {"add": "created", "delete": "deleted"}.get(edit.kind, "changed")
    return f"applied: {done} {label} {edit.stats}. The user agreed, and the file on disk is up to date."


def _diff(edit: FileEdit, label: str) -> str:
    """What the user reads before they agree: every changed line, each on a line of its own."""
    lines = difflib.unified_diff(
        _lines(edit.before),
        _lines(edit.after),
        fromfile="(new file)" if edit.kind == "add" else label,
        tofile="(deleted)" if edit.kind == "delete" else label,
    )
    return "".join(lines).rstrip("\n")


def _lines(text: str) -> list[str]:
    """Split at newlines only: other separators stay in their line, where the view marks them."""
    lines = [f"{line}\n" for line in text.split("\n")]
    last = lines.pop()
    if last != "\n":
        lines.append(f"{last}\\ No newline at end of file\n")
    return lines


def _line_ending(edit: FileEdit) -> str:
    """The line ending to write. Raises EditRefused when the file is not the one that was edited."""
    try:
        if edit.path.resolve() != edit.path:
            raise EditRefused("its path now leads somewhere else")
        raw = edit.path.read_bytes().decode("utf-8") if edit.path.exists() else ""
    except UnicodeDecodeError as exc:
        raise EditRefused("it is not UTF-8 text") from exc
    except (OSError, RuntimeError) as exc:
        raise EditRefused(str(exc)) from exc
    crlf = raw.count("\r\n")
    if raw.replace("\r\n", "\n").replace("\r", "\n") != edit.before:
        raise EditRefused("it changed in the meantime; read it again")
    if raw.count("\r") != crlf or crlf not in (0, raw.count("\n")):
        raise EditRefused("it mixes different line endings")
    return "\r\n" if crlf else "\n"
