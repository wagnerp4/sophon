"""`/sandbox` at the chat prompt: the session side of the verbs in harness.sandbox_commands."""

from __future__ import annotations

import os
import sys
from typing import Any


def _emit(msg: str) -> None:
    from cli.chat import _emit as emit  # looked up at call time so tests can patch it

    emit(msg)


def _vm_up(state: Any) -> None:
    from cli.vm_commands import handle_vm

    handle_vm(state, "up")


def sandbox_check(harness: Any, name: str) -> list[str]:
    """Probe a profile's guarantees on this host, through the runner the model's commands use."""
    from harness.sandbox_check import report, run_check
    from harness.sandbox_profile import BUILTINS, canonical_name, parse_profiles
    from integrations.shell.runner import ShellSession
    from integrations.shell.sandbox import to_wsl_path

    profile = harness.sandbox_profile
    if name:
        profiles, errors = parse_profiles(harness.policy.sandboxes)
        key = canonical_name(name)
        profile = {**BUILTINS, **profiles}.get(key)
        if profile is None:
            return [f"error: {errors.get(key) or f'no sandbox profile named {name}'}"]
    if profile is None:
        return [f"error: {harness.resolve_sandbox().error}"]
    workspace = harness.workspace_path()
    session = ShellSession(cwd=workspace)
    session.use_profile(profile, mode=profile.mode, workspace=workspace)

    def run(command: str) -> tuple[int, str]:
        result = session.run(command, timeout_s=30)
        return result.exit_code, result.output

    inside = to_wsl_path if sys.platform == "win32" else str
    outcomes = run_check(
        run, profile.mode, net=profile.net, workspace=workspace, inside=inside
    )
    return report(profile.name, profile.mode, outcomes, net=profile.net)


def enter_sandbox_shell(state: Any, name: str) -> bool:
    from harness import ensure_harness
    from harness.sandbox_commands import enter_shell

    lines, profile = enter_shell(state, ensure_harness(state), name)
    if profile is not None:
        os.environ["SOPHON_SHELL_TOOLS"] = "1"
        if profile.mode == "vm":
            _vm_up(state)
    for line in lines:
        _emit(line)
    return False


def leave_sandbox_shell(state: Any) -> None:
    from harness import ensure_harness
    from harness.sandbox_commands import leave_shell

    for line in leave_shell(state, ensure_harness(state)):
        _emit(line)


def handle_sandbox(state: Any, arg: str) -> bool:
    """Run one /sandbox verb for this session."""
    from harness import ensure_harness
    from harness.sandbox_commands import sandbox_command

    harness = ensure_harness(state)
    verb, _, rest = arg.strip().partition(" ")
    if verb.lower() == "enter":
        return enter_sandbox_shell(state, rest.strip())
    if verb.lower() == "leave":
        leave_sandbox_shell(state)
        return False
    if verb.lower() == "check":
        for line in sandbox_check(harness, rest.strip()):
            _emit(line)
        return False
    lines, switched = sandbox_command(harness, arg)
    for line in lines:
        _emit(line)
    if switched and harness.sandbox == "vm":
        os.environ["SOPHON_SHELL_TOOLS"] = "1"
        _emit(
            "shell tools: on for this session; shell_exec runs inside the VM"
            " without permission prompts"
        )
        _vm_up(state)
    return False
