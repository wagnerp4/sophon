"""Ask the user about a proposed edit at once, and write it when they agree.

For the views that answer approvals by id: the app, the browser and ACP clients. The terminal keeps
its review queue. Nothing is written without an answer, and never over a file that changed since the
edit was made.
"""

from __future__ import annotations

import difflib
from pathlib import Path

from cli.code_assist import (
    ChangeSet,
    FileEdit,
    apply_changeset_to_disk,
    display_path,
    ensure_assist,
)
from cli.host.event_log import redact_text
from cli.session_io import active_approvals
from harness.approval import DECISION_ONCE, RISK_HIGH, RISK_UNDOABLE, PermissionRequest

# The name of the question, not of a tool: the tool is editor_propose_edit.
APPLY_EDIT = "apply_edit"


class EditRefused(Exception):
    """The edit cannot be written. The text says why; the file is as it was."""


def settle_edit(state: object, edit: FileEdit, root: Path | None) -> str:
    """Ask about the pending edit and write it or drop it. Returns what the model is told."""
    from cli.approval_registry import NO_ANSWER, summary_cut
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
    try:
        if summary_cut(request):
            raise EditRefused("it is too long to show. Propose it in smaller parts")
        _check_shown_as_written(edit, request.summary)
        _line_ending(edit)
        if _ask_permission(request) != DECISION_ONCE:
            if active_approvals().unanswered:
                return f"{NO_ANSWER} {label} was not changed."
            return (
                f"error: the user did not agree to this edit. {label} was not changed."
            )
        ending = _line_ending(edit)
    except EditRefused as exc:
        return f"error: {label} was not changed: {exc}."
    finally:
        controller.decline_pending()
    agreed = ChangeSet()  # this edit only, whatever else may be waiting
    agreed.edits[str(edit.path)] = edit
    errors = apply_changeset_to_disk(agreed, direction="after", newline=ending)
    if errors:
        return "error: the edit could not be written: " + "; ".join(errors)
    controller.pending = agreed
    controller.accept_pending()
    done = {"add": "created", "delete": "deleted"}.get(edit.kind, "changed")
    return f"applied: {done} {label} {edit.stats}. The user agreed, and the file on disk is up to date."


def _check_shown_as_written(edit: FileEdit, diff: str) -> None:
    """Raises EditRefused when the user would not see what is written."""
    if _changed_lines(redact_text(diff)) != _changed_lines(diff):
        raise EditRefused(
            "a changed line or the file name has text that looks like a secret, which is masked on "
            "screen, so the user cannot check it. Ask them to make this change themselves"
        )
    if "\r" in edit.after:
        raise EditRefused(
            "its new text has \\r in it. End lines with \\n only; the file keeps its line endings"
        )
    try:
        edit.after.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise EditRefused("its new text has half of a character in it") from exc


def _changed_lines(diff: str) -> list[str]:
    return [line for line in diff.split("\n") if line.startswith(("+", "-"))]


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
