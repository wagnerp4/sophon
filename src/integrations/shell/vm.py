from __future__ import annotations

import base64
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

