"""`/vm`: the sandbox VM of the active profile, from the chat prompt."""

from __future__ import annotations

from typing import Any

_PLAIN_VERBS = (
    "status",
    "up",
    "wait",
    "down",
    "reset",
    "setup",
    "ssh",
    "provision",
    "net",
)
# The first up of a VM downloads its base image, so it gets the long limit too.
_TIMEOUTS = {
    "setup": 900.0,
    "up": 900.0,
    "wait": 960.0,
    "down": 60.0,
    "reset": 90.0,
    "provision": 3600.0,
}
_USAGE = "usage: /vm [status|up|wait|down|reset|setup|ssh|net|push [FOLDER]|exec CMD|provision RECIPE]"


def _emit(msg: str) -> None:
    from cli.chat import _emit as emit  # looked up at call time so tests can patch it

    emit(msg)


def _exec(state: Any, profile: Any, name: str, command: str) -> None:
    from integrations.shell.vm import VM_HOME, vm_exec

    if not command.strip():
        _emit("usage: /vm exec COMMAND")
        return
    on_vm = profile is not None and profile.mode == "vm"
    code, output = vm_exec(
        command,
        cwd=str(getattr(state.shell_session, "vm_cwd", "") or VM_HOME),
        timeout_s=120,
        name=name,
        net=profile.net if on_vm else "",
        allow=profile.net_spec if on_vm else "",
    )
    _emit(output)
    _emit(f"(exit {code})")


def _push(harness: Any, name: str, rest: str) -> None:
    """The workspace, or a folder in it, into the guest: no secret files, nothing git ignores."""
    from integrations.shell.vm import vm_push

    workspace = harness.workspace_path()
    folder = (workspace / rest.strip()).resolve() if rest.strip() else workspace
    if not folder.is_dir() or (folder != workspace and workspace not in folder.parents):
        _emit("usage: /vm push [FOLDER inside the workspace]")
        return
    _emit(vm_push(folder, name=name)[1])


def handle_vm(state: Any, arg: str) -> bool:
    """Run one /vm verb. Every verb acts on the VM of the active profile, or the default VM."""
    from harness import ensure_harness
    from integrations.shell.vm import (
        DESKTOP_VERBS,
        vm_control,
        vm_desktop,
        vm_name,
        vm_up_args,
    )

    harness = ensure_harness(state)
    profile = harness.sandbox_profile
    name = vm_name(profile)
    action, _, rest = arg.strip().partition(" ")
    action = action.lower() or "status"
    if action == "exec":
        _exec(state, profile, name, rest)
    elif action == "push":
        _push(harness, name, rest)
    elif (
        action in DESKTOP_VERBS
    ):  # screen, input, reboot and snapshots, from outside the guest
        _emit(vm_desktop(action, rest, name=name)[1])
    elif action not in _PLAIN_VERBS:
        _emit(_USAGE)
        verbs = (usage.split("  ")[0] for usage, _limit in DESKTOP_VERBS.values())
        _emit("       /vm " + " | ".join(verbs))
    else:
        if action in ("setup", "wait", "provision"):
            _emit(f"(vm {action}: this can take several minutes)")
        extra: list[str] = []
        if action == "up":
            on_vm = profile is not None and profile.mode == "vm"
            extra = vm_up_args(profile if on_vm else None)
        elif action == "provision":
            extra = [
                rest.strip()
            ]  # scripts/vm-provision/RECIPE.sh, run inside the guest
        timeout_s = _TIMEOUTS.get(action, 120.0)
        _code, output = vm_control(action, *extra, name=name, timeout_s=timeout_s)
        if name:
            _emit(f"(vm {name})")
        _emit(output)
        if action == "up":
            _emit("(booting in the background; /vm status shows when ssh is ready)")
        if action == "ssh":
            _emit("(run that in a WSL terminal for an interactive shell)")
    return False
