from __future__ import annotations

import os
import stat
import subprocess
import sys
from pathlib import Path

SANDBOX_MODES = ("read-only", "workspace-write", "full", "vm")
_LANDLOCK_LAUNCHER = Path(__file__).with_name("landlock.py")

# Never looked up on PATH: the project's own .venv/bin can come first there, and a bwrap planted
# in it would run every confined command unconfined.
_WSL_BWRAP = "/usr/bin/bwrap"
_BWRAP_PATHS = (_WSL_BWRAP, "/bin/bwrap", "/run/current-system/sw/bin/bwrap")


def normalize_sandbox(value: object) -> str:
    token = str(value or "full").strip().lower().replace("_", "-")
    if token in ("readonly", "read-only"):
        return "read-only"
    if token in ("workspace-write", "workspace"):
        return "workspace-write"
    if token in ("vm", "qemu"):
        return "vm"
    return "full"


def protected_paths(workspace: Path) -> list[Path]:
    root = workspace / ".sophon"
    names = (
        root / "harness.yaml",
        root / "harness.local.yaml",
        workspace / ".env",
    )
    return [path for path in names if path.exists()]


def to_wsl_path(path: Path) -> str:
    text = str(path.resolve())
    if len(text) >= 2 and text[1] == ":":
        drive = text[0].lower()
        rest = text[2:].replace("\\", "/")
        if not rest.startswith("/"):
            rest = "/" + rest
        return f"/mnt/{drive}{rest}"
    return text.replace("\\", "/")


def bwrap_argv(
    command: str,
    *,
    program: str,
    workspace: Path,
    cwd: Path,
    mode: str,
    path_map,
) -> list[str]:
    ws = path_map(workspace)
    here = path_map(cwd)
    argv = [program, "--die-with-parent", "--unshare-net", "--ro-bind", "/", "/"]
    if mode == "workspace-write":
        argv.extend(["--bind", ws, ws])
        for path in protected_paths(workspace):
            mapped = path_map(path)
            argv.extend(["--ro-bind", mapped, mapped])
    argv.extend(["--chdir", here, "bash", "-lc", command])
    return argv


def _root_controlled(name: str) -> Path | None:
    """The real path behind name, or None if anyone but root could change where it leads.

    Looks at every step: each directory, each symlink on the way, and the file. Judging only the
    final target would let a user choose which of root's programs a link names.
    """
    here = Path("/")
    todo = list(reversed(Path(name).parts))
    links = 0
    while todo:
        part = todo.pop()
        if part == "..":
            here = here.parent
            continue
        step = here / part
        info = os.lstat(step)
        if info.st_uid != 0:
            return None
        if stat.S_ISLNK(info.st_mode):
            links += 1
            if links > 40:
                return None
            target = Path(os.readlink(step))
            todo.extend(reversed(target.parts))
            continue
        # In a sticky directory (/nix/store) others cannot replace what root put there.
        sticky_dir = stat.S_ISDIR(info.st_mode) and info.st_mode & stat.S_ISVTX
        if info.st_mode & (stat.S_IWGRP | stat.S_IWOTH) and not sticky_dir:
            return None
        here = step
    return here


def trusted_bwrap() -> str | None:
    """bubblewrap from a fixed system path that no unprivileged user can alter, or None."""
    for name in _BWRAP_PATHS:
        try:
            real = _root_controlled(name)
        except OSError:
            continue
        if real is not None and real.is_file() and os.access(real, os.X_OK):
            return str(real)
    return None


def _wsl_bwrap_available() -> bool:
    cached = getattr(_wsl_bwrap_available, "cached", None)
    if cached is not None:
        return bool(cached)
    try:
        proc = subprocess.run(
            ["wsl.exe", "-d", "Debian", "--", "test", "-x", _WSL_BWRAP],
            capture_output=True,
            text=True,
            timeout=8,
            check=False,
        )
        ok = proc.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        ok = False
    setattr(_wsl_bwrap_available, "cached", ok)
    return ok


def windows_confined_argv(command: str, *, workspace: Path, cwd: Path, mode: str) -> list[str] | str:
    if not _wsl_bwrap_available():
        return "error: sandbox unavailable"
    inner = bwrap_argv(
        command, program=_WSL_BWRAP, workspace=workspace, cwd=cwd, mode=mode, path_map=to_wsl_path
    )
    script = " ".join(_sh_quote(part) for part in inner)
    return ["wsl.exe", "-d", "Debian", "--", "bash", "-lc", script]


def _sh_quote(part: str) -> str:
    return "'" + part.replace("'", "'\"'\"'") + "'"


def landlock_argv(command: str, *, workspace: Path, mode: str) -> list[str]:
    """Launcher argv. It restricts itself and then execs the shell, so no preexec_fn is involved."""
    shell = os.environ.get("SHELL") or shutil.which("bash") or "/bin/sh"
    launcher = [sys.executable, "-I", "-S", str(_LANDLOCK_LAUNCHER)]
    return [*launcher, "--mode", mode, "--workspace", str(workspace.resolve()), "--", shell, "-c", command]


def linux_confined_argv(command: str, *, workspace: Path, cwd: Path, mode: str) -> list[str] | str:
    if landlock_supported():
        return landlock_argv(command, workspace=workspace, mode=mode)
    bwrap = trusted_bwrap() if sys.platform.startswith("linux") else None
    if not bwrap:
        return "error: sandbox unavailable"
    return bwrap_argv(
        command,
        program=bwrap,
        workspace=workspace,
        cwd=cwd,
        mode=mode,
        path_map=lambda path: str(path.resolve()),
    )


def landlock_supported() -> bool:
    if not sys.platform.startswith("linux"):
        return False  # elsewhere the Landlock syscall numbers mean something else
    cached = getattr(landlock_supported, "cached", None)
    if cached is None:
        from integrations.shell.landlock import abi_version

        cached = abi_version() >= 1
        setattr(landlock_supported, "cached", cached)
    return bool(cached)


def _probe_landlock() -> bool:
    try:
        fd = _landlock_create(handled=_READ_BITS)
    except OSError:
        return False
    if fd < 0:
        return False
    os.close(fd)
    return True


_READ_BITS = (1 << 0) | (1 << 2) | (1 << 3)
_WRITE_BITS = _READ_BITS | (1 << 1) | (1 << 4) | (1 << 5) | (1 << 7) | (1 << 8) | (1 << 12)


def _syscall(number: int, *args: int) -> int:
    libc = __import__("ctypes").CDLL(None, use_errno=True)
    syscall = libc.syscall
    syscall.restype = __import__("ctypes").c_long
    result = int(syscall(number, *args))
    if result < 0:
        err = __import__("ctypes").get_errno()
        raise OSError(err, os.strerror(err))
    return result


def _landlock_numbers() -> tuple[int, int, int]:
    machine = os.uname().machine
    if machine in ("x86_64", "amd64"):
        return 444, 445, 446
    if machine in ("aarch64", "arm64"):
        return 444, 445, 446
    return 444, 445, 446


def _landlock_create(handled: int) -> int:
    import ctypes

    class Attr(ctypes.Structure):
        _fields_ = [("handled_access_fs", ctypes.c_uint64)]

    create, _add, _restrict = _landlock_numbers()
    attr = Attr(handled)
    return _syscall(create, ctypes.addressof(attr), ctypes.sizeof(attr), 0)


def apply_landlock(workspace: Path, mode: str) -> None:
    import ctypes

    class PathAttr(ctypes.Structure):
        _fields_ = [("allowed_access", ctypes.c_uint64), ("parent_fd", ctypes.c_int32)]

    _create, add_rule, restrict_self = _landlock_numbers()
    handled = _WRITE_BITS if mode == "workspace-write" else _READ_BITS
    ruleset = _landlock_create(handled=handled)
    try:
        root_fd = os.open("/", os.O_PATH | os.O_CLOEXEC)
        try:
            attr = PathAttr(_READ_BITS, root_fd)
            _syscall(add_rule, ruleset, 1, ctypes.addressof(attr), 0)
        finally:
            os.close(root_fd)
        if mode == "workspace-write":
            ws_fd = os.open(str(workspace), os.O_PATH | os.O_CLOEXEC)
            try:
                attr = PathAttr(_WRITE_BITS, ws_fd)
                _syscall(add_rule, ruleset, 1, ctypes.addressof(attr), 0)
            finally:
                os.close(ws_fd)
        _syscall(restrict_self, ruleset, 0)
    finally:
        os.close(ruleset)


def popen_captured(argv: list[str], *, cwd: Path, timeout_s: float, job: bool = False) -> tuple[int, str]:
    if job and sys.platform == "win32":
        return _run_windows_job(argv, cwd=cwd, timeout_s=timeout_s)
    try:
        proc = subprocess.run(
            argv,
            cwd=str(cwd),
            text=True,
            encoding="utf-8",
            errors="replace",
            capture_output=True,
            check=False,
            timeout=timeout_s,
        )
    except subprocess.TimeoutExpired:
        return 124, f"error: command timed out after {timeout_s:.0f}s"
    except Exception as exc:
        return 1, f"error: {exc}"
    output = (proc.stdout or "") + (proc.stderr or "")
    text = output.rstrip() if output.strip() else f"(exit {proc.returncode})"
    return int(proc.returncode), text


def _run_windows_job(argv: list[str], *, cwd: Path, timeout_s: float) -> tuple[int, str]:
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    job = kernel32.CreateJobObjectW(None, None)
    proc = subprocess.Popen(
        argv,
        cwd=str(cwd),
        text=True,
        encoding="utf-8",
        errors="replace",
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        if job:
            kernel32.AssignProcessToJobObject(job, ctypes.c_void_p(int(proc._handle)))
        try:
            stdout, stderr = proc.communicate(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            proc.kill()
            try:
                proc.communicate(timeout=2)
            except Exception:
                pass
            return 124, f"error: command timed out after {timeout_s:.0f}s"
        output = (stdout or "") + (stderr or "")
        text = output.rstrip() if output.strip() else f"(exit {proc.returncode})"
        return int(proc.returncode or 0), text
    finally:
        if job:
            kernel32.CloseHandle(job)


def confined_preexec(workspace: Path, mode: str):
    def _inner() -> None:
        apply_landlock(workspace, mode)

    return _inner
