from __future__ import annotations

import base64
import re
import sys
import time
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


def _argv(*args: str, name: str = "") -> list[str]:
    script = _script_path()
    which = ["--name", name] if name else []  # a named VM has its own disk, port and sockets
    if sys.platform == "win32":
        # Through wsl_exec_argv: a plain `wsl.exe -- bash script ARGS` lets a shell expand the arguments first.
        return wsl_exec_argv(wsl_distro(), ["bash", to_wsl_path(script), *which, *args])
    return ["bash", str(script), *which, *args]


def vm_control(action: str, *extra: str, name: str = "", timeout_s: float = 120.0) -> tuple[int, str]:
    return popen_captured(_argv(action, *extra, name=name), cwd=_script_path().parent, timeout_s=timeout_s)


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
    if getattr(profile, "allow", ()):
        args += ["--allow-b64", _b64(",".join(profile.allow))]  # base64: a * must not meet a shell on the way
    if getattr(profile, "credentials", ()):
        from utils.device.env_bootstrap import sophon_project_root

        # The proxy reads the values from sophon's own .env when a request needs one. No copy is made.
        args += ["--routes-b64", _b64(profile.routes_text)]
        args += ["--env-file-b64", _b64(_for_script(Path(sophon_project_root()) / ".env"))]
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


# Verbs that see and drive a VM from outside the guest: usage after /vm, and how long each may take.
DESKTOP_VERBS: dict[str, tuple[str, float]] = {
    "screenshot": ("screenshot [FILE]", 30.0),
    "type": ("type TEXT", 150.0),
    "key": ("key COMBO   (ctrl+alt+f2, super+ret, esc)", 30.0),
    "click": ("click X Y [left|right|middle]", 30.0),
    "reboot": ("reboot [--hard]", 150.0),
    "snapshot": ("snapshot NAME", 300.0),
    "restore": ("restore NAME", 300.0),
    "snapshots": ("snapshots", 30.0),
    "forget": ("forget NAME", 60.0),
}


def shot_path(name: str = "", label: str = "") -> Path:
    """data/vm/NAME[-LABEL]-DATE-TIME.png under the project root. data/ is not tracked by git."""
    from utils.device.env_bootstrap import sophon_project_root

    stem = "-".join(part for part in (name or "vm", label, time.strftime("%Y%m%d-%H%M%S")) if part)
    return Path(sophon_project_root()) / "data" / "vm" / f"{stem}.png"


# What a verb's arguments may look like. They come from the model too, so nothing is passed on trust.
_SNAPSHOT_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,30}$")
_KEY_COMBO = re.compile(r"^[A-Za-z0-9+_]{1,60}$")
_SHOWN = re.compile(r"^(?:screenshot \d+x\d+|screen): (.+\.png)$", re.MULTILINE)


def result_images(output: str) -> list[str]:
    """The image files a vm_desktop result names: the screenshot, or the watchdog's view of a guest
    that did not come back. Chat attaches them for a model that takes images."""
    return [path for path in _SHOWN.findall(output) if Path(path).is_file()]


def _for_script(path: Path) -> str:
    """The path as the VM script sees it: QEMU runs in WSL when sophon runs on Windows."""
    return to_wsl_path(path) if sys.platform == "win32" else str(path)


def vm_desktop(verb: str, rest: str = "", *, name: str = "") -> tuple[int, str]:
    """Screen, input, reboot and snapshots of a VM, from outside the guest. Behind /vm and the vm_* tools."""
    words = rest.split()
    shot: Path | None = None  # a file QEMU writes: the screenshot, or the watchdog's when the guest stays away
    if verb == "screenshot":
        shot = Path(rest.strip()).expanduser().resolve() if rest.strip() else shot_path(name)
        if shot.suffix.lower() != ".png":
            shot = shot.with_name(shot.name + ".png")
        args = ["screenshot", _for_script(shot)]
    elif verb == "type" and rest:
        args = ["type-b64", _b64(rest)]
    elif verb == "key" and len(words) == 1 and _KEY_COMBO.match(words[0]):
        args = ["key", words[0]]
    elif (
        verb == "click"
        and len(words) in (2, 3)
        and all(word.isdigit() for word in words[:2])
        and words[2:] in ([], ["left"], ["right"], ["middle"])
    ):
        args = ["click", *words]
    elif verb == "reboot" and words in ([], ["--hard"]):
        shot = shot_path(name, "watchdog")
        args = ["reboot", *words, "--shot", _for_script(shot)]
    elif verb == "restore" and len(words) == 1 and _SNAPSHOT_NAME.match(words[0]):
        shot = shot_path(name, "watchdog")
        args = ["restore", words[0], "--shot", _for_script(shot)]
    elif verb in ("snapshot", "forget") and len(words) == 1 and _SNAPSHOT_NAME.match(words[0]):
        args = [verb, words[0]]
    elif verb == "snapshots" and not words:
        args = ["snapshots"]
    else:
        return 2, f"usage: /vm {DESKTOP_VERBS[verb][0]}" if verb in DESKTOP_VERBS else f"unknown verb {verb!r}"
    if shot is not None:
        shot.parent.mkdir(parents=True, exist_ok=True)
    code, output = vm_control(*args, name=name, timeout_s=DESKTOP_VERBS[verb][1])
    if shot is not None:
        output = output.replace(_for_script(shot), str(shot))
    if verb == "screenshot" and code == 0:
        output = f"screenshot {output.split(' ', 1)[0]}: {shot}"
    return code, output.strip()


def vm_push(folder: Path, *, name: str = "", max_mb: int | None = None) -> tuple[int, str]:
    """Copy a folder into the VM as ~/work/NAME, without secret files and without what git ignores."""
    extra = ["--max-mb", str(max_mb)] if max_mb else []
    return vm_control("push", _for_script(folder.resolve()), *extra, name=name, timeout_s=600.0)


def vm_exec(
    command: str, *, cwd: str = VM_HOME, timeout_s: float = 60.0, net: str = "", name: str = "", allow: str = ""
) -> tuple[int, str]:
    """Run in the VM. With net, the script refuses a VM that was booted with a different network.
    allow is the profile's net_spec: another allow-list or other credential routes are refused too."""
    inner = max(1, int(timeout_s))
    extra = [net] if net else []
    if net == "allowlist":
        extra.append(_b64(allow))
    return popen_captured(
        _argv("exec-b64", str(inner), _b64(cwd), _b64(command), *extra, name=name),
        cwd=_script_path().parent,
        timeout_s=inner + 30,
    )
