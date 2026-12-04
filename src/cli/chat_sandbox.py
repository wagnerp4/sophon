"""`/sandbox` and `/vm` for the chat REPL and TUI, outside chat.py.

Each takes the session state and an emit callback, so long runs (`/vm setup`) report before
they start.
"""

from __future__ import annotations

import os
from collections.abc import Callable

Emit = Callable[[str], None]

VM_USAGE = (
    "usage: /vm [status|up|wait|down|reset|setup|ssh|exec CMD|provision RECIPE]\n"
    "       /vm [screenshot [FILE]|type TEXT|key COMBO|click X Y|reboot [--hard]]\n"
    "       /vm [snapshot NAME|restore NAME|snapshots|forget NAME]"
)
# The first up of a VM downloads its base image, so it gets the long limit too.
_VM_TIMEOUTS = {"setup": 900.0, "up": 900.0, "wait": 960.0, "down": 60.0, "reset": 900.0, "provision": 3600.0}


def run_sandbox(state: object, arg: str, emit: Emit) -> None:
    from harness import ensure_harness
    from harness.sandbox_commands import enter_shell, sandbox_command

    harness = ensure_harness(state)
    verb, _, rest = arg.strip().partition(" ")
    if verb.lower() == "enter":
        lines, profile = enter_shell(state, harness, rest.strip())
        if profile is not None and profile.mode == "vm":
            run_vm(state, "up", emit)
        for line in lines:
            emit(line)
        return
    if verb.lower() == "leave":
        leave_sandbox(state, emit)
        return
    lines, switched = sandbox_command(harness, arg)
    for line in lines:
        emit(line)
    if switched and harness.sandbox == "vm":
        os.environ["SOPHON_SHELL_TOOLS"] = "1"
        emit(
            "shell tools: on for this session; shell_exec runs inside the VM without permission prompts"
        )
        run_vm(state, "up", emit)


def leave_sandbox(state: object, emit: Emit) -> None:
    from harness import ensure_harness
    from harness.sandbox_commands import leave_shell

    for line in leave_shell(state, ensure_harness(state)):
        emit(line)


def run_vm(state: object, arg: str, emit: Emit) -> None:
    from harness import ensure_harness
    from integrations.shell.vm import (
        DESKTOP_VERBS,
        VM_HOME,
        vm_control,
        vm_desktop,
        vm_exec,
        vm_name,
        vm_up_args,
    )

    # Every verb acts on the VM of the active profile: a named one, or the default VM.
    resolution = ensure_harness(state).resolve_sandbox()
    if resolution.profile is None:
        # A broken profile may have meant a VM of its own: the default one is not a stand-in.
        emit(resolution.error or "error: sandbox unavailable")
        return
    profile = resolution.profile
    name = vm_name(profile)
    action, _, rest = arg.strip().partition(" ")
    action = action.lower() or "status"
    if action == "exec":
        if not rest.strip():
            emit("usage: /vm exec COMMAND")
            return
        session = getattr(state, "shell_session", None)
        code, output = vm_exec(
            rest,
            cwd=str(getattr(session, "vm_cwd", "") or VM_HOME),
            timeout_s=120,
            name=name,
        )
        emit(output)
        emit(f"(exit {code})")
        return
    if action in DESKTOP_VERBS:  # screen, input, reboot and snapshots, from outside the guest
        try:
            _code, output, _image = vm_desktop(
                action, rest, name=name, net=profile.net if profile.mode == "vm" else ""
            )
        except (OSError, RuntimeError, ValueError) as exc:  # a FILE that cannot be made, ~nouser
            output = f"error: {exc}"
        emit(output)
        return
    if action not in ("status", "up", "wait", "down", "reset", "setup", "ssh", "provision"):
        emit(VM_USAGE)
        return
    if action in ("setup", "wait", "provision", "reset"):
        emit(f"(vm {action}: this can take several minutes)")
    extra: list[str] = []
    vm_profile = profile if profile.mode == "vm" else None
    if action == "up":
        extra = vm_up_args(vm_profile)
    if action in ("setup", "reset") and vm_profile is not None:
        extra = ["--image", vm_profile.image]  # a first setup builds the VM from it
    if action == "provision":
        extra = [rest.strip()]  # scripts/vm-provision/RECIPE.sh, run inside the guest
    code, output = vm_control(
        action, *extra, name=name, timeout_s=_VM_TIMEOUTS.get(action, 120.0)
    )
    if name:
        emit(f"(vm {name})")
    emit(output)
    if action == "up" and code == 0:
        emit("(booting in the background; /vm status shows when ssh is ready)")
    if action == "ssh":
        emit("(run that in a WSL terminal for an interactive shell)")
