"""`/sandbox` and `/vm` for the chat REPL and TUI, outside chat.py.

Each takes the session state and an emit callback, so long runs (`/vm setup`) report before
they start.
"""

from __future__ import annotations

import os
from collections.abc import Callable

Emit = Callable[[str], None]

VM_USAGE = "usage: /vm [status|up|wait|down|reset|setup|ssh|exec CMD]"
_VM_TIMEOUTS = {"setup": 900.0, "wait": 960.0, "down": 60.0, "reset": 90.0}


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
    from integrations.shell.vm import VM_HOME, vm_control, vm_exec

    action, _, rest = arg.strip().partition(" ")
    action = action.lower() or "status"
    if action == "exec":
        if not rest.strip():
            emit("usage: /vm exec COMMAND")
            return
        session = getattr(state, "shell_session", None)
        code, output = vm_exec(
            rest, cwd=str(getattr(session, "vm_cwd", "") or VM_HOME), timeout_s=120
        )
        emit(output)
        emit(f"(exit {code})")
        return
    if action not in ("status", "up", "wait", "down", "reset", "setup", "ssh"):
        emit(VM_USAGE)
        return
    if action in ("setup", "wait"):
        emit(f"(vm {action}: this can take several minutes)")
    extra: list[str] = []
    if action == "up":
        from harness import ensure_harness
        from integrations.shell.vm import vm_up_args

        profile = ensure_harness(state).sandbox_profile
        extra = vm_up_args(
            profile if profile is not None and profile.mode == "vm" else None
        )
    code, output = vm_control(action, *extra, timeout_s=_VM_TIMEOUTS.get(action, 120.0))
    emit(output)
    if action == "up" and code == 0:
        emit("(booting in the background; /vm status shows when ssh is ready)")
    if action == "ssh":
        emit("(run that in a WSL terminal for an interactive shell)")
