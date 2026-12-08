"""The model's handle on its VM from outside the guest: screen, keyboard, pointer, reboot, checkpoints.

Offered only while the active sandbox profile is a VM (SandboxProfile.allows_tool), and they act on
that profile's VM. Each asks first unless an allow rule covers it. Deleting a checkpoint stays a
human command: /vm forget.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from harness.sandbox_profile import VM_TOOL_NAMES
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
        "Type text on the VM's keyboard (US layout), at most 500 characters per call. A newline presses "
        "Enter. The text goes to whatever has keyboard focus on the VM's display.",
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


# What each tool declares. Anything else in a call is refused: the permission prompt shows every
# argument, and padding could push the one that acts out of the user's view.
_DECLARED = {
    tool["function"]["name"]: frozenset(tool["function"]["parameters"]["properties"])
    for tool in VM_TOOLS
}


def vm_chat_tools() -> list[dict[str, Any]]:
    return list(VM_TOOLS) if shell_tools_enabled() else []


def _pixel(value: object) -> str:
    try:
        return str(int(float(str(value))))  # models send 300, 300.0 or "300"
    except (ValueError, OverflowError):  # "middle", 1e999
        return "?"


def undeclared(name: str, arguments: dict[str, Any]) -> str:
    """An error for arguments the tool's schema does not declare, else "". Checked before the user
    is asked: a padded extra argument could push the text that matters out of the prompt."""
    extra = sorted(str(key) for key in arguments if key not in _DECLARED.get(name, ()))
    if not extra:
        return ""
    allowed = ", ".join(sorted(_DECLARED.get(name, ()))) or "none"
    return f"error: {name} takes no {', '.join(map(repr, extra))[:200]} (arguments: {allowed})"


def execute_vm_tool(
    name: str, arguments: dict[str, Any], *, vm: str = "", net: str = ""
) -> tuple[str, Path | None]:
    """The tool's text result, and the image this call made (a screenshot, or the watchdog's)."""
    if name not in VM_TOOL_NAMES:
        return f"error: unknown vm tool {name!r}", None
    refusal = undeclared(name, arguments)
    if refusal:
        return refusal, None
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
    code, output, image = vm_desktop(name.removeprefix("vm_"), rest, name=vm, net=net)
    if code != 0 and not output.startswith("error"):
        output = f"error: {output}"
    return output, image


def run_vm_tool(state: object, name: str, arguments: dict[str, Any]) -> str:
    """Run a vm_* tool on the VM of the session's profile, held to that profile's network. The image
    the call made is left on the session, where the tool loop attaches it for a model that takes images."""
    from harness import ensure_harness
    from integrations.shell.vm import vm_name

    profile = ensure_harness(state).sandbox_profile
    net = (
        str(getattr(profile, "net", "") or "")
        if getattr(profile, "mode", "") == "vm"
        else ""
    )
    try:
        output, image = execute_vm_tool(name, arguments, vm=vm_name(profile), net=net)
    except (OSError, RuntimeError, ValueError) as exc:
        return f"error: {exc}"
    if image is not None:
        state.tool_images = [str(image)]
    return output
