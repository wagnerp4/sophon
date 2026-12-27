from __future__ import annotations

import os
import sys
from typing import TYPE_CHECKING

from harness.approval import DECISION_DENY, DECISION_ONCE, DECISION_PERSIST, PermissionRequest
from cli.command_text import command_text, rows_of
from cli.key_prompt import redact_secrets

if TYPE_CHECKING:
    from harness.gate import Harness

_CHOICES = {
    "1": DECISION_ONCE,
    "2": DECISION_PERSIST,
    "3": DECISION_DENY,
}


_DIALOG_COLUMNS = 64  # what the Textual dialog shows in one row beside its scrollbar
_INDENT = 4


def _field(name: str, text: object, columns: int) -> str:
    """One field of the prompt, all of it, in rows of at most columns.

    Later rows are indented and carry a mark when the row only goes on, so nothing in the text can
    pass for a line of the prompt.
    """
    text = command_text(redact_secrets(str(text or "-")))
    rows = rows_of(f"{name}: {text}", max(columns - _INDENT, 8))
    return "\n".join(
        row if index == 0 else ("  > " if wrapped else " " * _INDENT) + row
        for index, (row, wrapped) in enumerate(rows)
    )


def _terminal_columns() -> int:
    """The columns of the terminal the prompt is printed to, one spare. 80 when it has none."""
    try:
        return (os.get_terminal_size(sys.stderr.fileno()).columns or 80) - 1
    except (AttributeError, ValueError, OSError):
        return 79


def format_permission_prompt(
    request: PermissionRequest,
    *,
    once: str = "1",
    persist: str = "2",
    deny: str = "3",
    columns: int = _DIALOG_COLUMNS,
) -> str:
    persist_rules = ", ".join(request.persist_rules) if request.persist_rules else "nothing"
    lines = [
        f"Allow {command_text(request.tool)}?",
        _field("cwd", request.cwd, columns),
        _field("workspace", request.workspace, columns),
        _field("detail", request.summary, columns),
        _field(f"{persist} will add", persist_rules, columns),
        f"{once} allow this time",
        f"{persist} add command to allow-list",
        f"{deny} decline",
        "On Windows the command is PowerShell. Option 2 stores the program as a prefix,",
        "except shells, interpreters, runners, git and wrappers, which store the exact command.",
        "Left and right move. Enter confirms.",
    ]
    if request.reason:
        lines.insert(1, _field("reason", request.reason, columns))
    if request.persist_note:
        lines.insert(-1, _field("note", request.persist_note, columns))
    return "\n".join(lines)


def _permission_choice_map() -> dict[str, str]:
    try:
        from cli.tui.keybinds import permission_keys
    except Exception:
        return dict(_CHOICES)
    mapping = {
        "permission_once": DECISION_ONCE,
        "permission_persist": DECISION_PERSIST,
        "permission_deny": DECISION_DENY,
    }
    out: dict[str, str] = {}
    for action, decision in mapping.items():
        key = str(permission_keys().get(action, "") or "").strip().lower()
        if key:
            out[key] = decision
    for key, decision in _CHOICES.items():
        out.setdefault(key, decision)
    return out


def prompt_stdio(request: PermissionRequest) -> str:
    choices = _permission_choice_map()
    once = next((key for key, decision in choices.items() if decision == DECISION_ONCE), "1")
    persist = next((key for key, decision in choices.items() if decision == DECISION_PERSIST), "2")
    deny = next((key for key, decision in choices.items() if decision == DECISION_DENY), "3")
    text = format_permission_prompt(request, once=once, persist=persist, deny=deny, columns=_terminal_columns())
    try:
        tty = bool(sys.stdin.isatty())
    except Exception:
        tty = False
    if not tty:
        return DECISION_DENY
    print(text, file=sys.stderr, flush=True)
    hint = "/".join(dict.fromkeys((once, persist, deny)))
    while True:
        try:
            raw = input(f"permission [{hint}]: ").strip().lower()
        except EOFError:
            return DECISION_DENY
        if raw in choices:
            return choices[raw]
        print("enter " + hint, file=sys.stderr, flush=True)


def harness_system_hint(harness: "Harness") -> str:
    mode = harness.mode
    workspace = harness.workspace_path()
    if mode == "plan":
        return (
            f"Harness mode is plan. Workspace is {workspace}. "
            "You may read files and list directories inside the workspace. "
            "Do not run shell_exec or propose edits until the user runs /mode agent."
        )
    if mode == "chat":
        return (
            f"Harness mode is chat. Workspace is {workspace}. "
            "Answer from context and read tools. Do not run shell_exec or propose edits."
        )
    if harness.sandbox == "vm":
        guest = "Debian 13" if getattr(harness.sandbox_profile, "image", "") == "debian" else "Ubuntu 22.04"
        return (
            f"Harness sandbox is vm. Workspace is {workspace}. "
            f"shell_exec runs inside a disposable {guest} VM as user sophon (passwordless sudo, "
            "starting in /home/sophon/work), not on the user's machine. Use bash syntax there. "
            "You may install packages, write files and run programs inside the VM freely; the user can reset it. "
            "shell_ls, shell_read, shell_cd and shell_pwd act inside the VM too. The VM cannot see the host "
            "workspace: read the project with editor_read, and change it through editor_propose_edit. "
            "The vm_* tools work from outside the guest and each asks the user first: vm_screenshot, vm_type, "
            "vm_key and vm_click see and drive its display, vm_snapshot saves a checkpoint, vm_snapshots lists "
            "them, vm_restore rolls back to one, and vm_reboot restarts the VM and waits for it."
        )
    return (
        f"Harness policy is in effect. Workspace is {workspace}. "
        "File writes go through editor_propose_edit and wait for Review. "
        "shell_exec requires approval unless the command prefix is on the allow-list. "
        "Do not claim unrestricted disk access."
    )
