"""The model's handle on its VM from outside the guest: screen, keyboard, pointer, reboot, checkpoints.

Offered only while the active sandbox profile is a VM (SandboxProfile.allows_tool), and they act on
that profile's VM. Deleting a checkpoint stays a human command: /vm forget.
"""

from __future__ import annotations

from typing import Any

from integrations.shell.runner import shell_tools_enabled
from integrations.shell.vm import vm_desktop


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
    "name": {"type": "string", "description": "Lowercase letters, digits and hyphens."}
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
        "Save a checkpoint of the VM, disk and memory, under a name. Take one before a risky change. "
        "An existing checkpoint of that name is replaced.",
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

VM_TOOL_NAMES = frozenset(tool["function"]["name"] for tool in VM_TOOLS)
# The ones that change the VM. Plan and chat mode and research children do not get them.
VM_ACTING_TOOLS = VM_TOOL_NAMES - {"vm_screenshot", "vm_snapshots"}


def vm_chat_tools() -> list[dict[str, Any]]:
    return list(VM_TOOLS) if shell_tools_enabled() else []


def _pixel(value: object) -> str:
    try:
        return str(int(float(str(value))))  # models send 300, 300.0 or "300"
    except ValueError:
        return "?"


def execute_vm_tool(name: str, arguments: dict[str, Any], *, vm: str = "") -> str:
    if name not in VM_TOOL_NAMES:
        return f"error: unknown vm tool {name!r}"
    rest = ""
    if name == "vm_type":
        rest = str(arguments.get("text") or "")
    elif name == "vm_key":
        rest = str(arguments.get("combo") or "").strip()
    elif name == "vm_click":
        rest = f"{_pixel(arguments.get('x'))} {_pixel(arguments.get('y'))} {arguments.get('button') or 'left'}"
    elif name == "vm_reboot":
        rest = "--hard" if arguments.get("hard") is True else ""
    elif name in ("vm_snapshot", "vm_restore"):
        rest = str(arguments.get("name") or "").strip()
    code, output = vm_desktop(name.removeprefix("vm_"), rest, name=vm)
    if code == 0:
        return output
    return output if output.startswith("error") else f"error: {output}"


def run_vm_tool(state: object, name: str, arguments: dict[str, Any]) -> str:
    """Run a vm_* tool on the VM of the session's profile. The image files its result names are
    left on the session, where the tool loop picks them up for a model that takes images."""
    from harness import ensure_harness
    from integrations.shell.vm import result_images, vm_name

    try:
        output = execute_vm_tool(
            name, arguments, vm=vm_name(ensure_harness(state).sandbox_profile)
        )
    except (OSError, ValueError) as exc:
        return f"error: {exc}"
    state.tool_images = result_images(output)
    return output
