from __future__ import annotations

import base64
import os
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
    "screenshot": ("screenshot [FILE.png]", 30.0),
    "type": ("type TEXT   (at most 500 characters at once)", 150.0),
    "key": ("key COMBO   (ctrl+alt+f2, super+ret, esc)", 30.0),
    "click": ("click X Y [left|right|middle]", 30.0),
    "reboot": ("reboot [--hard]", 150.0),
    "snapshot": ("snapshot NAME", 300.0),
    "restore": ("restore NAME", 300.0),
    "snapshots": ("snapshots", 30.0),
    "forget": ("forget NAME", 60.0),
}

# What a verb's arguments may look like. They come from the model too, so nothing is passed on trust.
_SNAPSHOT_NAME = re.compile(r"^[a-z][a-z0-9-]{0,30}$")
_KEY_COMBO = re.compile(r"^[A-Za-z0-9+_]{1,60}$")
_PIXEL = re.compile(r"^\d{1,5}$")
# The most a type verb sends at once. The permission prompt shows all of it (harness/gate.py).
TYPE_PROMPT_LIMIT = 500


def shot_path(name: str = "", label: str = "") -> Path:
    """A new file data/vm/NAME[-LABEL]-DATE-TIME[-N].png under the project root, created empty so
    no other screenshot gets its name: each result keeps its own image. data/ is not tracked by git."""
    from utils.device.env_bootstrap import sophon_project_root

    folder = Path(sophon_project_root()) / "data" / "vm"
    folder.mkdir(parents=True, exist_ok=True)
    stem = "-".join(part for part in (name or "vm", label, time.strftime("%Y%m%d-%H%M%S")) if part)
    for n in range(1, 1000):
        path = folder / (f"{stem}.png" if n == 1 else f"{stem}-{n}.png")
        try:
            os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        except FileExistsError:
            continue
        return path
    raise OSError(f"no free screenshot name for {stem} in {folder}")


def _for_script(path: Path) -> str:
    """The path as the VM script sees it: QEMU runs in WSL when sophon runs on Windows."""
    return to_wsl_path(path) if sys.platform == "win32" else str(path)


def _desktop_args(verb: str, rest: str, name: str) -> tuple[list[str], Path | None] | str | None:
    """Script arguments for a verb, and the file QEMU may write: the screenshot, or the watchdog's
    when the guest stays away. None when the arguments are not acceptable, a message when a file
    the human named cannot be written."""
    words = rest.split()
    if verb == "screenshot":
        if not rest.strip():
            shot = shot_path(name)
        else:  # a file the human names on /vm
            named = rest.strip()
            if named.endswith(("/", "\\")) or Path(named).expanduser().is_dir():
                return f"error: {named} is a folder: name a file in it, such as {Path(named) / 'shot.png'}"
            shot = Path(named).expanduser().resolve()
            if shot.suffix.lower() != ".png":
                shot = shot.with_name(shot.name + ".png")
            if not shot.parent.is_dir():  # never made here: a typo would leave folders behind
                return f"error: no folder {shot.parent}"
        return ["screenshot", _for_script(shot)], shot
    if verb == "type" and rest and len(rest) <= TYPE_PROMPT_LIMIT:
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
    if verb == "reboot" and words in ([], ["--hard"]):
        shot = shot_path(name, "watchdog")
        return ["reboot", *words, "--shot", _for_script(shot)], shot
    if verb == "restore" and len(words) == 1 and _SNAPSHOT_NAME.match(words[0]):
        shot = shot_path(name, "watchdog")
        return ["restore", words[0], "--shot", _for_script(shot)], shot
    if verb in ("snapshot", "forget") and len(words) == 1 and _SNAPSHOT_NAME.match(words[0]):
        return [verb, words[0]], None
    if verb == "snapshots" and not words:
        return ["snapshots"], None
    return None


def vm_desktop(verb: str, rest: str = "", *, name: str = "", net: str = "") -> tuple[int, str, Path | None]:
    """Screen, input, reboot and snapshots of a VM, from outside the guest. Behind /vm and the vm_* tools.

    Returns the exit code, the output, and the image this call made: the screenshot, or the watchdog's
    view of a guest that did not come back. Only that file is ever attached, never a path the output
    names: the output carries the guest's boot log. With net, a VM booted with another network is refused.
    """
    if verb not in DESKTOP_VERBS:
        return 2, f"unknown verb {verb!r}", None
    planned = _desktop_args(verb, rest, name)
    if planned is None:
        return 2, f"usage: /vm {DESKTOP_VERBS[verb][0]}", None
    if isinstance(planned, str):
        return 2, planned, None
    args, shot = planned
    code, output = vm_control(*args, name=name, net=net, timeout_s=DESKTOP_VERBS[verb][1])
    if shot is None:
        return code, output.strip(), None
    output = output.replace(_for_script(shot), str(shot))
    written = shot.is_file() and shot.stat().st_size > 0
    reserved = verb != "screenshot" or not rest.strip()  # by shot_path, not named by the human
    if reserved and not written:
        shot.unlink(missing_ok=True)
    if verb == "screenshot" and code == 0:
        output = f"screenshot {output.split(' ', 1)[0]}: {shot}"
    return code, output.strip(), shot if written and (reserved or code == 0) else None
