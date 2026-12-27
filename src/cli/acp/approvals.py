"""How an ACP client asks the user about a command or an edit, and what its answer means."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from cli.acp.translate import short_title, text_block, text_content, tool_kind
from cli.command_text import command_text, show_hidden
from cli.edit_approval import APPLY_EDIT
from cli.host.event_log import redact_text
from harness.approval import (
    DECISION_DENY,
    DECISION_ONCE,
    DECISION_PERSIST,
    RISK_UNDOABLE,
)

if TYPE_CHECKING:
    from cli.code_assist import FileEdit

# A longer file goes as the text of its changes, not as two whole versions.
MAX_DIFF_CHARS = 200_000
# Orca cuts the text of a question after 4,000 characters.
MAX_QUESTION_CHARS = 3_900


def permission_request(
    data: dict[str, Any], tool_call_id: str, edit: FileEdit | None
) -> tuple[dict[str, Any], dict[str, Any]]:
    """For an approval.request record: the update that shows it in the chat, and the toolCall and
    options of session/request_permission.

    A client may show only the title of a question (Orca does, without its line breaks) or, when
    there is none, only the raw input and that cut. So the question has all of the text in one of
    them, or says where to read it.
    """
    text = command_text(str(data.get("summary") or ""))
    tool = str(data.get("tool") or "tool")
    if tool == APPLY_EDIT:
        shown, about, title = _edit(data, text, edit)
    else:
        shown, about = _command(data, text)
        title = text or tool
    call = {"toolCallId": tool_call_id, "status": "pending", **shown}
    asked = {**call, "name": tool, "rawInput": f"{text}\n\n{about}"}
    asked.pop("title", None)
    if len(asked["rawInput"]) > MAX_QUESTION_CHARS:
        asked["title"] = title
        del asked["rawInput"]
    return call, {"toolCall": asked, "options": _options(data)}


def _options(data: dict[str, Any]) -> list[dict[str, str]]:
    """Nobody may allow what was not shown in full, so a cut request can only be denied."""
    edit = data.get("tool") == APPLY_EDIT
    options = []
    if data.get("summary_cut") is not True:
        name = "Apply" if edit else "Allow once"
        options.append((DECISION_ONCE, name, "allow_once"))
        if data.get("persist_offered") is True and data.get("risk") == RISK_UNDOABLE:
            options.append((DECISION_PERSIST, "Always allow", "allow_always"))
    options.append((DECISION_DENY, "Discard" if edit else "Deny", "reject_once"))
    return [
        {"optionId": option, "name": name, "kind": kind}
        for option, name, kind in options
    ]


def _command(data: dict[str, Any], command: str) -> tuple[dict[str, Any], str]:
    tool = str(data.get("tool") or "tool")
    lines = []
    if data.get("cwd"):
        lines.append(f"In {show_hidden(str(data['cwd']))}{_sandbox(data)}")
    if data.get("risk") == RISK_UNDOABLE:
        lines.append("Stays inside the project.")
    else:
        lines.append(
            "It can change things outside the project, or things that cannot be undone."
        )
    if data.get("reason") and data["reason"] != tool:
        lines.append(f"Asked because: {show_hidden(str(data['reason']))}")
    if data.get("summary_cut") is True:
        lines.append(
            "This is too long to show in full, so it can only be denied. Ask for a shorter one."
        )
    about = "\n\n".join(lines)
    block = {"type": "content", "content": text_block(about)}
    content = [*text_content(command), block]
    return {
        "title": short_title(command) or tool,
        "kind": tool_kind(tool),
        "content": content,
    }, about


def _sandbox(data: dict[str, Any]) -> str:
    profile = str(data.get("sandbox_profile") or "")
    if profile == "full":
        return ", without a sandbox"
    return f", sandbox: {show_hidden(profile)}" if profile else ""


def _edit(
    data: dict[str, Any], diff: str, edit: FileEdit | None
) -> tuple[dict[str, Any], str, str]:
    if edit is None or len(edit.before) + len(edit.after) > MAX_DIFF_CHARS:
        content = text_content(diff)
        title = "Change a file"
    else:
        block = {
            "type": "diff",
            "path": str(edit.path),
            "newText": _file_text(edit.after),
        }
        if edit.kind != "add":
            block["oldText"] = _file_text(edit.before)
        content = [block]
        verb = {"add": "Create", "delete": "Delete"}.get(edit.kind, "Edit")
        title = f"{verb} {show_hidden(edit.path.name)}"
    where = "Stays inside the project."
    if data.get("in_project") is not True:
        where = "The file is outside the project."
        title += " (outside the project)"
    lines = diff.count("\n") + 1
    long = (
        f"{title}? This change is long ({lines} lines) and does not fit here. "
        f"Read it in the chat above before you apply it. {where}"
    )
    return {"title": title, "kind": "edit", "content": content}, where, long


def _file_text(text: str) -> str:
    """Secrets masked and hidden characters written out, except the tabs that code indents with."""
    return "\t".join(show_hidden(part) for part in redact_text(text).split("\t"))


def decision_of(result: Any, options: list[dict[str, str]]) -> str:
    """The user's answer. Whatever is not one of the options that were offered is a no."""
    outcome = result.get("outcome") if isinstance(result, dict) else None
    if not isinstance(outcome, dict) or outcome.get("outcome") != "selected":
        return DECISION_DENY
    option = outcome.get("optionId")
    offered = [item["optionId"] for item in options]
    return option if isinstance(option, str) and option in offered else DECISION_DENY
