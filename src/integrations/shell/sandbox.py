from __future__ import annotations

import base64
import os
import shutil
import signal
import subprocess
import sys
import tempfile
from pathlib import Path

SANDBOX_MODES = ("read-only", "workspace-write", "full", "vm")
_LANDLOCK_LAUNCHER = Path(__file__).with_name("landlock.py")
_SECRET_WORDS = frozenset(
    {"KEY", "KEYS", "TOKEN", "TOKENS", "SECRET", "SECRETS", "PASSWORD", "PASSWD", "CREDENTIAL", "CREDENTIALS", "AUTH", "COOKIE"}
)  # fmt: skip
_SECRET_NAMES = frozenset(
    {"XAUTHORITY", "DBUS_SESSION_BUS_ADDRESS", "GPG_AGENT_INFO", "WSL_INTEROP", "DOCKER_HOST", "KUBECONFIG", "XDG_RUNTIME_DIR"}
)  # fmt: skip


def normalize_sandbox(value: object) -> str:
    token = str(value or "full").strip().lower().replace("_", "-")
    if token in ("readonly", "read-only"):
        return "read-only"
    if token in ("workspace-write", "workspace"):
        return "workspace-write"
    if token in ("vm", "qemu"):
        return "vm"
    return "full"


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
    inner: list[str],
    *,
    workspace: Path,
    cwd: Path,
    mode: str,
    path_map,
    binds: tuple[str, ...] = (),
    ro_binds: tuple[str, ...] = (),
    home: str = "",
    mnt: bool = True,
    keep: tuple[str, ...] = (),
    env: dict[str, str] | None = None,
) -> list[str]:
    """bubblewrap prefix followed by the command to run inside it.

    Everything is read-only except the workspace in workspace-write. /dev, /proc, /tmp and /run
    are fresh: device files work, the command sees only its own processes, and the sockets
    under /run (docker, agents, WSL interop to Windows programs) are not there.

    With home, the home directory and /mnt (the Windows drives under WSL) are empty too, apart
    from the tool directories Landlock also allows and the paths in keep: no ~/.ssh, no browser
    profile, no other project. With env, the command starts from exactly that environment.
    """
    from integrations.shell.landlock import (
        HOME_CONFIG,
        READONLY_NAMES,
        TOOL_HOMES,
        is_hidden_name,
    )

    writable = mode == "workspace-write"
    if writable:
        # The policy folder has to exist to be bound read-only, else harness.local.yaml could be created.
        (workspace / ".sophon").mkdir(exist_ok=True)
    ws = path_map(workspace)
    argv = ["bwrap", "--die-with-parent", "--new-session", "--unshare-all", "--ro-bind", "/", "/"]
    argv += ["--dev", "/dev", "--proc", "/proc", "--tmpfs", "/tmp", "--tmpfs", "/run"]
    if home:
        argv += ["--tmpfs", home, *(("--tmpfs", "/mnt") if mnt else ())]
        for path in (*(f"{home}/{rel}" for rel in (*TOOL_HOMES, *HOME_CONFIG)), *keep):
            argv += ["--ro-bind-try", path, path]  # only what exists
    if env is not None:
        argv.append("--clearenv")
        for name, value in env.items():
            argv += ["--setenv", name, value]
    argv += ["--bind" if writable else "--ro-bind", ws, ws]
    for entry in sorted(workspace.iterdir()):
        mapped = path_map(entry)
        if is_hidden_name(entry.name) and entry.is_file():
            argv += ["--ro-bind", "/dev/null", mapped]
        elif writable and entry.name in READONLY_NAMES:
            argv += ["--ro-bind", mapped, mapped]
    for path in binds:
        argv += ["--bind", path, path]
    for path in ro_binds:
        argv += ["--ro-bind", path, path]
    return [*argv, "--chdir", path_map(cwd), *inner]


def wsl_distro() -> str:
    return os.environ.get("SOPHON_WSL_DISTRO", "").strip() or "Debian"


def _which_bwrap_wsl() -> bool:
    cached = getattr(_which_bwrap_wsl, "cached", None)
    if cached is not None:
        return bool(cached)
    try:
        proc = subprocess.run(
            ["wsl.exe", "-d", wsl_distro(), "--", "which", "bwrap"],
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


def wsl_home() -> str:
    """The home directory inside the WSL distro, asked once. Empty when it cannot be found."""
    cached = getattr(wsl_home, "cached", None)
    if cached is not None:
        return str(cached)
    try:
        proc = subprocess.run(
            ["wsl.exe", "-d", wsl_distro(), "--", "printenv", "HOME"],
            capture_output=True, text=True, timeout=8, check=False,
        )  # fmt: skip
        found = (proc.stdout or "").strip() if proc.returncode == 0 else ""
    except (OSError, subprocess.TimeoutExpired):
        found = ""
    found = found if found.startswith("/") else ""
    wsl_home.cached = found
    return found


def _wsl_env(home: str) -> dict[str, str]:
    """What a confined command starts with under WSL. The login shell wsl.exe runs has read the
    real ~/.profile, and whatever that exports must not come along."""
    bins = [f"{home}/.local/bin", f"{home}/.cargo/bin", f"{home}/go/bin"]
    system = ["/usr/local/sbin", "/usr/local/bin", "/usr/sbin", "/usr/bin", "/sbin", "/bin"]
    return {"HOME": home, "PATH": ":".join(bins + system), "LANG": "C.UTF-8", "TERM": "dumb"}


def windows_confined_argv(
    command: str, *, workspace: Path, cwd: Path, mode: str, backend: str = "auto"
) -> list[str] | str:
    if backend not in ("auto", "bwrap"):
        return f"error: sandbox unavailable (backend {backend!r} is not available from Windows; use auto or bwrap)"
    distro = wsl_distro()
    if not _which_bwrap_wsl():
        return (
            f"error: sandbox unavailable (no bubblewrap in WSL distro {distro!r}:"
            f" wsl -d {distro} -- sudo apt install bubblewrap, or set SOPHON_WSL_DISTRO)"
        )
    home = wsl_home()
    if not home:
        return f"error: sandbox unavailable (cannot find the home directory in WSL distro {distro!r})"
    # Not a login shell: with the home directory emptied there is no profile to read.
    inner = bwrap_argv(
        ["bash", "-c", command], workspace=workspace, cwd=cwd, mode=mode, path_map=to_wsl_path,
        home=home, env=_wsl_env(home),
    )  # fmt: skip
    return wsl_exec_argv(distro, inner)


def wsl_exec_argv(distro: str, argv: list[str]) -> list[str]:
    """Run argv inside a WSL distro, exactly as given.

    `wsl.exe -- CMD` hands the command line to a shell first, which expands $(...), $VAR and
    backticks before anything else runs: a confined command escaped that way, since the expansion
    happened outside bubblewrap. --exec starts the program without that shell. The argv travels
    base64-encoded on top, so no quoting rule on the way can change it.
    """
    script = " ".join(_sh_quote(part) for part in argv)
    encoded = base64.b64encode(script.encode("utf-8")).decode("ascii")
    return ["wsl.exe", "-d", distro, "--exec", "bash", "-lc", f'eval "$(echo {encoded} | base64 -d)"']


def _sh_quote(part: str) -> str:
    return "'" + part.replace("'", "'\"'\"'") + "'"


def landlock_argv(command: str, *, workspace: Path, mode: str, tmp: str = "") -> list[str]:
    """Launcher argv. It restricts itself and then execs the shell, so no preexec_fn is involved."""
    shell = os.environ.get("SHELL") or shutil.which("bash") or "/bin/sh"
    argv = [sys.executable, "-I", "-S", str(_LANDLOCK_LAUNCHER), "--mode", mode, "--workspace", str(workspace.resolve())]
    if tmp:
        argv += ["--tmp", tmp]
    if sys.prefix != sys.base_prefix:
        # The launcher runs with -S and cannot see this venv. Without it, the venv's python fails inside.
        argv += ["--read", sys.prefix]
    for extra in os.environ.get("SOPHON_SANDBOX_READ", "").split(os.pathsep):
        if extra.strip():
            argv += ["--read", extra.strip()]
    return [*argv, "--", shell, "-c", command]


def choose_layers(want: str, *, bwrap: bool, landlock: bool, interop: bool) -> tuple[str, ...] | str:
    """Which confinement layers to stack for a profile backend, or why none can be used.

    auto and bwrap stack Landlock inside bubblewrap when both are there. landlock runs alone.
    A wanted backend that is missing is an error, never a quiet downgrade.
    """
    if want == "bwrap" or (want == "auto" and bwrap):
        if not bwrap:
            return "error: sandbox unavailable (profile wants bubblewrap: sudo apt install bubblewrap)"
        return ("bwrap", "landlock") if landlock else ("bwrap",)
    if want not in ("auto", "landlock"):
        return f"error: sandbox unavailable (backend {want!r} is not a confined shell backend)"
    if not landlock:
        if want == "landlock":
            return "error: sandbox unavailable (profile wants Landlock: needs ABI 4 and a local filesystem)"
        return (
            "error: sandbox unavailable (needs bubblewrap, or Landlock ABI 4 with the workspace"
            " on a local filesystem)"
        )
    if interop:
        return (
            "error: sandbox unavailable (this WSL distro can start Windows programs and Landlock"
            " alone cannot stop that: install bubblewrap or set [interop] enabled=false in /etc/wsl.conf)"
        )
    return ("landlock",)


def linux_confined_argv(
    command: str, *, workspace: Path, cwd: Path, mode: str, tmp: str = "", backend: str = "auto"
) -> list[str] | str:
    """bubblewrap namespaces with Landlock inside, or what the profile's backend asks for.

    bubblewrap hides what Landlock cannot (pathname sockets, UDP, WSL interop). Landlock adds
    the read allow-list bubblewrap lacks.
    """
    bwrap = shutil.which("bwrap")
    layers = choose_layers(
        backend, bwrap=bool(bwrap), landlock=landlock_usable(workspace), interop=wsl_interop_enabled()
    )
    if isinstance(layers, str):
        return layers
    layered = "landlock" in layers
    # Not a login shell: it would read the profile in a home directory that is empty in there.
    inner = landlock_argv(command, workspace=workspace, mode=mode, tmp=tmp) if layered else ["bash", "-c", command]
    if "bwrap" not in layers:
        return inner
    home = os.path.realpath(os.path.expanduser("~"))
    argv = bwrap_argv(
        inner,
        workspace=workspace,
        cwd=cwd,
        mode=mode,
        path_map=lambda path: str(path.resolve()),
        binds=(tmp,) if tmp else (),
        ro_binds=(str(_LANDLOCK_LAUNCHER),) if layered else (),
        home=home,
        mnt=os.path.isdir("/mnt"),
        keep=_kept_paths(home),
    )
    argv[0] = str(bwrap)
    return argv


def _kept_paths(home: str) -> tuple[str, ...]:
    """Paths under the emptied home directory, /mnt, /tmp or /run that a command still needs to
    run: this interpreter and its venv, SOPHON_SANDBOX_READ, and PATH entries inside the home
    directory. Never the home directory itself, and no Windows directory just because it is on PATH."""
    named = [sys.prefix, sys.base_prefix, *os.environ.get("SOPHON_SANDBOX_READ", "").split(os.pathsep)]
    on_path = os.environ.get("PATH", "").split(os.pathsep)
    kept: list[str] = []
    hidden = (home + "/", "/mnt/", "/tmp/", "/run/")  # every place the sandbox empties
    for entry, roots in [(e, hidden) for e in named] + [(e, (home + "/",)) for e in on_path]:
        real = os.path.realpath(entry) if os.path.isabs(entry.strip()) else ""
        if real.startswith(roots) and real not in kept:
            kept.append(real)
    return tuple(kept)


def wsl_interop_enabled() -> bool:
    for name in ("WSLInterop", "WSLInterop-late"):
        try:
            if Path("/proc/sys/fs/binfmt_misc", name).read_text(encoding="utf-8").startswith("enabled"):
                return True
        except OSError:
            continue
    return False


def landlock_usable(workspace: Path) -> bool:
    """Landlock is there and its rules reach this workspace. They do not on WSL drvfs (9p)."""
    if not landlock_supported():
        return False
    cache: dict[str, bool] = landlock_usable.__dict__.setdefault("cache", {})
    key = str(workspace.resolve())
    if key not in cache:
        probe = landlock_argv("exit 0", workspace=workspace, mode="read-only")
        cache[key] = popen_captured(probe, cwd=workspace, timeout_s=20)[0] == 0
    return cache[key]


def landlock_supported() -> bool:
    cached = getattr(landlock_supported, "cached", None)
    if cached is None:
        from integrations.shell.landlock import abi_version

        cached = abi_version() >= 4  # ABI 3 for truncate, ABI 4 for the TCP rules
        setattr(landlock_supported, "cached", cached)
    return bool(cached)


def _dotenv_keys(workspace: Path) -> set[str]:
    from integrations.shell.landlock import is_hidden_name
    from utils.device import env_bootstrap

    files = [entry for entry in workspace.iterdir() if is_hidden_name(entry.name)] if workspace.is_dir() else []
    if env_bootstrap.DOTENV_LOAD_PATH is not None:
        files.append(Path(env_bootstrap.DOTENV_LOAD_PATH))
    keys: set[str] = set()
    for path in files:
        try:
            keys.update(env_bootstrap.parse_dotenv_assignments(path.read_text(encoding="utf-8-sig", errors="replace")))
        except OSError:
            continue
    return keys


def confined_env(workspace: Path, *, tmp: str = "") -> dict[str, str]:
    """Environment for a confined command.

    Hiding .env on disk is pointless while its values sit in the environment the command
    inherits. Drops what .env defines, names that look like credentials, and agent sockets.
    """
    dropped = _SECRET_NAMES | _dotenv_keys(workspace)
    env = {
        key: value
        for key, value in os.environ.items()
        if key not in dropped and not key.startswith("SSH_") and not _SECRET_WORDS & set(key.upper().split("_"))
    }
    if tmp:
        env.update(TMPDIR=tmp, TMP=tmp, TEMP=tmp)
    return env


def run_confined(
    command: str, *, workspace: Path, cwd: Path, mode: str, timeout_s: float, backend: str = "auto"
) -> tuple[int, str]:
    """Run a shell command confined on Linux. Its scratch directory lives as long as the command."""
    with tempfile.TemporaryDirectory(prefix="sophon-sbx-") as scratch:
        argv = linux_confined_argv(command, workspace=workspace, cwd=cwd, mode=mode, tmp=scratch, backend=backend)
        if isinstance(argv, str):
            return 1, argv
        env = confined_env(workspace, tmp=scratch)
        return popen_captured(argv, cwd=cwd, timeout_s=timeout_s, env=env, isolate=True)


def popen_captured(
    argv: list[str],
    *,
    cwd: Path,
    timeout_s: float,
    job: bool = False,
    env: dict[str, str] | None = None,
    isolate: bool = False,
) -> tuple[int, str]:
    if job and sys.platform == "win32":
        return _run_windows_job(argv, cwd=cwd, timeout_s=timeout_s)
    options: dict = {"env": env}
    if isolate:
        # Own session and no terminal on stdin: a confined command must not reach the TUI's tty,
        # and a timeout has to take its children down with it.
        options.update(stdin=subprocess.DEVNULL, start_new_session=True)
    try:
        proc = subprocess.Popen(
            argv, cwd=str(cwd), text=True, encoding="utf-8", errors="replace",
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, **options,
        )  # fmt: skip
    except Exception as exc:
        return 1, f"error: {exc}"
    try:
        stdout, stderr = proc.communicate(timeout=timeout_s)
    except subprocess.TimeoutExpired:
        _kill(proc, group=isolate)
        return 124, f"error: command timed out after {timeout_s:.0f}s"
    output = (stdout or "") + (stderr or "")
    text = output.rstrip() if output.strip() else f"(exit {proc.returncode})"
    return int(proc.returncode), text


def _kill(proc: subprocess.Popen, *, group: bool) -> None:
    try:
        if group and hasattr(os, "killpg"):
            os.killpg(proc.pid, signal.SIGKILL)
        else:
            proc.kill()
    except OSError:
        pass
    try:
        proc.communicate(timeout=5)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        pass  # it was killed above; a process that still does not answer is left to the OS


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
