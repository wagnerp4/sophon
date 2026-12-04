"""The model's handle on its VM from outside the guest: screen, keyboard, pointer, reboot, checkpoints.

Offered only while the active sandbox profile is a VM (SandboxProfile.allows_tool), and they act on
that profile's VM. Each asks first unless an allow rule covers it. Deleting a checkpoint stays a
human command: /vm forget.
"""

from __future__ import annotations

from typing import Any

from integrations.shell.runner import shell_tools_enabled


def _tool(
    name: str,
    description: str,
    properties: dict[str, Any] | None = None,
    *required: str,
) -> dict[str, Any]:
    parameters = {
        "type": "object",
        "properties": properties or {},
        "additionalProperties": False,
    }
    if required:
        parameters["required"] = list(required)
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": parameters,
        },
    }


_CHECKPOINT = {
    "name": {
        "type": "string",
        "description": "A lowercase letter, then lowercase letters, digits and hyphens.",
    }
}

VM_TOOLS: list[dict[str, Any]] = [
    _tool(
        "vm_screenshot",
        "Save a PNG of the VM's whole display on the host and return its path and size. "
        "Works whatever state the guest is in.",
    ),
    _tool(
        "vm_type",
        "Type text on the VM's keyboard (US layout). A newline presses Enter. "
        "The text goes to whatever has keyboard focus on the VM's display.",
        {"text": {"type": "string"}},
        "text",
    ),
    _tool(
        "vm_key",
        "Press one key combination on the VM's keyboard, for example super+ret, ctrl+alt+f2, alt+shift+q, esc.",
        {"combo": {"type": "string"}},
        "combo",
    ),
    _tool(
        "vm_click",
        "Click at a pixel of the VM's display. 0,0 is the top left corner; vm_screenshot reports the size.",
        {
            "x": {"type": "integer"},
            "y": {"type": "integer"},
            "button": {"type": "string", "enum": ["left", "right", "middle"]},
        },
        "x",
        "y",
    ),
    _tool(
        "vm_reboot",
        "Reboot the VM and wait until it answers again. hard=true resets it without asking the guest, "
        "for a guest that hangs. If it does not answer within 90 s, returns the end of the boot log "
        "and the path of a screenshot.",
        {"hard": {"type": "boolean"}},
    ),
    _tool(
        "vm_snapshot",
        "Save a checkpoint of the VM, disk and memory, under a new name. Take one before a risky change. "
        "A name that is taken is refused: pick another.",
        _CHECKPOINT,
        "name",
    ),
    _tool(
        "vm_restore",
        "Roll the VM back to a checkpoint. Everything done in the VM since then is lost.",
        _CHECKPOINT,
        "name",
    ),
    _tool("vm_snapshots", "List the VM's checkpoints."),
]


def vm_chat_tools() -> list[dict[str, Any]]:
    return list(VM_TOOLS) if shell_tools_enabled() else []
