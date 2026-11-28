from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

SANDBOX_MODES = ("read-only", "workspace-write", "full", "vm")
_LANDLOCK_LAUNCHER = Path(__file__).with_name("landlock.py")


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
    workspace: Path,
    cwd: Path,
    mode: str,
    path_map,
) -> list[str]:
    ws = path_map(workspace)
    here = path_map(cwd)
    argv = ["bwrap", "--die-with-parent", "--unshare-net", "--ro-bind", "/", "/"]
    if mode == "workspace-write":
        argv.extend(["--bind", ws, ws])
        for path in protected_paths(workspace):
            mapped = path_map(path)
            argv.extend(["--ro-bind", mapped, mapped])
    argv.extend(["--chdir", here, "bash", "-lc", command])
    return argv


def _which_bwrap_wsl() -> bool:
    cached = getattr(_which_bwrap_wsl, "cached", None)
    if cached is not None:
        return bool(cached)
    try:
        proc = subprocess.run(
            ["wsl.exe", "-d", "Debian", "--", "which", "bwrap"],
            capture_output=True,
            text=True,
            timeout=8,
            check=False,
        )
        ok = proc.returncode == 0 and bool((proc.stdout or "").strip())
    except (OSError, subprocess.TimeoutExpired):
        ok = False
    setattr(_which_bwrap_wsl, "cached", ok)
    return ok


def windows_confined_argv(command: str, *, workspace: Path, cwd: Path, mode: str) -> list[str] | str:
    if not _which_bwrap_wsl():
        return "error: sandbox unavailable"
    inner = bwrap_argv(command, workspace=workspace, cwd=cwd, mode=mode, path_map=to_wsl_path)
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
    bwrap = shutil.which("bwrap")
    if not bwrap:
        return "error: sandbox unavailable"
    argv = bwrap_argv(
        command,
        workspace=workspace,
        cwd=cwd,
        mode=mode,
        path_map=lambda path: str(path.resolve()),
    )
    argv[0] = bwrap
    return argv


def landlock_supported() -> bool:
    cached = getattr(landlock_supported, "cached", None)
    if cached is None:
        from integrations.shell.landlock import abi_version

        cached = abi_version() >= 4  # ABI 3 for truncate, ABI 4 for the TCP rules
        setattr(landlock_supported, "cached", cached)
    return bool(cached)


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
