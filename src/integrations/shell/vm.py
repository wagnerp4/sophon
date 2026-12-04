from __future__ import annotations

import base64
import re
import sys
from pathlib import Path

from integrations.shell.sandbox import (
    popen_captured,
    to_wsl_path,
    wsl_distro,
    wsl_exec_argv,
)

VM_HOME = "/home/sophon/work"


def _script_path() -> Path:
    from utils.device.env_bootstrap import sophon_project_root

    return Path(sophon_project_root()) / "scripts" / "sandbox-vm.sh"


def _argv(*args: str, name: str = "", net: str = "") -> list[str]:
    script = _script_path()
    which = ["--name", name] if name else []  # a named VM has its own disk, port and sockets
    if net:
        which += ["--want-net", net]  # verbs that drive the VM refuse one booted with another network
    if sys.platform == "win32":
        # Through wsl_exec_argv: a plain `wsl.exe -- bash script ARGS` lets a shell expand the arguments first.
        return wsl_exec_argv(wsl_distro(), ["bash", to_wsl_path(script), *which, *args])
    return ["bash", str(script), *which, *args]


def vm_control(
    action: str, *extra: str, name: str = "", net: str = "", timeout_s: float = 120.0
) -> tuple[int, str]:
    return popen_captured(_argv(action, *extra, name=name, net=net), cwd=_script_path().parent, timeout_s=timeout_s)


def vm_name(profile: object | None) -> str:
    """The VM a profile runs in. Empty for the default VM and for profiles that are not VMs."""
    return str(getattr(profile, "vm", "") or "") if getattr(profile, "mode", "") == "vm" else ""


def _b64(text: str) -> str:
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


def vm_up_args(profile: object | None) -> list[str]:
    """Boot options for a vm profile: guest network and limits. Arguments, not env: env does not cross wsl.exe."""
    if profile is None:
        return []
    args = ["--net", str(getattr(profile, "net", "full") or "full")]
    for flag, attr in (("--mem", "mem_mb"), ("--cpus", "cpus")):
        value = getattr(profile, attr, None)
        if value:
            args += [flag, str(value)]
    if getattr(profile, "disk_gb", None):
        args += ["--disk", f"{profile.disk_gb}G"]
    args += ["--image", str(getattr(profile, "image", "ubuntu") or "ubuntu")]
    if getattr(profile, "display", False):
        args.append("--display")
    return args


def vm_exec(
    command: str, *, cwd: str = VM_HOME, timeout_s: float = 60.0, net: str = "", name: str = ""
) -> tuple[int, str]:
    """Run in the VM. With net, the script refuses a VM that was booted with a different network."""
    inner = max(1, int(timeout_s))
    extra = [net] if net else []
    return popen_captured(
        _argv("exec-b64", str(inner), _b64(cwd), _b64(command), *extra, name=name),
        cwd=_script_path().parent,
        timeout_s=inner + 30,
    )


# Verbs that see and drive a VM from outside the guest: usage after /vm, and how long each may take.
DESKTOP_VERBS: dict[str, tuple[str, float]] = {
    "type": ("type TEXT", 150.0),
    "key": ("key COMBO   (ctrl+alt+f2, super+ret, esc)", 30.0),
    "click": ("click X Y [left|right|middle]", 30.0),
    "snapshot": ("snapshot NAME", 300.0),
    "snapshots": ("snapshots", 30.0),
    "forget": ("forget NAME", 60.0),
}

# What a verb's arguments may look like. They come from the model too, so nothing is passed on trust.
_SNAPSHOT_NAME = re.compile(r"^[a-z][a-z0-9-]{0,30}$")
_KEY_COMBO = re.compile(r"^[A-Za-z0-9+_]{1,60}$")
_PIXEL = re.compile(r"^\d{1,5}$")


def _desktop_args(verb: str, rest: str, name: str) -> tuple[list[str], Path | None] | None:
    """Script arguments for a verb, and the file QEMU may write. None when the arguments are not acceptable."""
    words = rest.split()
    if verb == "type" and rest:
        return ["type-b64", _b64(rest)], None
    if verb == "key" and len(words) == 1 and _KEY_COMBO.match(words[0]):
        return ["key", words[0]], None
    if (
        verb == "click"
        and len(words) in (2, 3)
        and all(_PIXEL.match(word) for word in words[:2])
        and words[2:] in ([], ["left"], ["right"], ["middle"])
    ):
        return ["click", *words], None
    if verb in ("snapshot", "forget") and len(words) == 1 and _SNAPSHOT_NAME.match(words[0]):
        return [verb, words[0]], None
    if verb == "snapshots" and not words:
        return ["snapshots"], None
    return None


def vm_desktop(verb: str, rest: str = "", *, name: str = "", net: str = "") -> tuple[int, str, Path | None]:
    """Screen, input, reboot and snapshots of a VM, from outside the guest. Behind /vm and the vm_* tools.

    Returns the exit code, the output, and the image this call made. With net, a VM booted with
    another network is refused.
    """
    if verb not in DESKTOP_VERBS:
        return 2, f"unknown verb {verb!r}", None
    planned = _desktop_args(verb, rest, name)
    if planned is None:
        return 2, f"usage: /vm {DESKTOP_VERBS[verb][0]}", None
    args, shot = planned
    code, output = vm_control(*args, name=name, net=net, timeout_s=DESKTOP_VERBS[verb][1])
    return code, output.strip(), None
