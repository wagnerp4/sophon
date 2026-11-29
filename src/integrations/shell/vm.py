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


def _argv(*args: str) -> list[str]:
    script = _script_path()
    if sys.platform == "win32":
        # Through wsl_exec_argv: a plain `wsl.exe -- bash script ARGS` lets a shell expand the arguments first.
        return wsl_exec_argv(wsl_distro(), ["bash", to_wsl_path(script), *args])
    return ["bash", str(script), *args]


def vm_control(action: str, *extra: str, timeout_s: float = 120.0) -> tuple[int, str]:
    return popen_captured(_argv(action, *extra), cwd=_script_path().parent, timeout_s=timeout_s)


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
    return args


def vm_exec(command: str, *, cwd: str = VM_HOME, timeout_s: float = 60.0, net: str = "") -> tuple[int, str]:
    """Run in the VM. With net, the script refuses a VM that was booted with a different network."""
    inner = max(1, int(timeout_s))
    extra = [net] if net else []
    return popen_captured(
        _argv("exec-b64", str(inner), _b64(cwd), _b64(command), *extra),
        cwd=_script_path().parent,
        timeout_s=inner + 30,
    )
