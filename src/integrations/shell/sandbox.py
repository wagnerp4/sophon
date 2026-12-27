from __future__ import annotations

import base64
import os
import posixpath
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

from integrations.shell.live_output import communicate, live_output_sink

SANDBOX_MODES = ("read-only", "workspace-write", "full", "vm")
_LANDLOCK_LAUNCHER = Path(__file__).with_name("landlock.py")
# Taken once, before any confined command runs. When sophon's own checkout is the workspace,
# workspace-write reaches landlock.py and .venv/bin/python, and a command that replaced them
# would have the next command's launcher run unconfined. The source goes in with -c, and the
# interpreter is the real file behind the venv's link.
_LAUNCHER_SOURCE = _LANDLOCK_LAUNCHER.read_text(encoding="utf-8")
_INTERPRETER = os.path.realpath(sys.executable)
_INTERPRETER_HOME = os.path.realpath(sys.base_prefix)


def _on_disk(path: str | Path) -> str:
    """The real path as the disk spells it. macOS folders ignore case, so ~/Code/proj and
    ~/code/proj are one folder, and a string comparison would miss that; elsewhere realpath."""
    real = os.path.realpath(path)
    if sys.platform != "darwin":
        return real  # before the import: Windows has no fcntl
    import fcntl

    if not hasattr(fcntl, "F_GETPATH"):
        return real

    head, rest = real, ""
    while head != "/" and not os.path.lexists(head):  # an absent name keeps its own spelling
        head, name = os.path.split(head)
        rest = os.path.join(name, rest) if rest else name
    try:
        fd = os.open(head, os.O_RDONLY | os.O_NONBLOCK)  # not stuck on a FIFO
        try:
            head = fcntl.fcntl(fd, fcntl.F_GETPATH, bytes(1024)).split(b"\0", 1)[0].decode()
        finally:
            os.close(fd)
    except (OSError, UnicodeDecodeError):
        return real
    return os.path.join(head, rest) if rest else head


def _own_code() -> tuple[str, ...]:
    """What sophon runs from, resolved: its package, its venv and, in a checkout, the files that
    decide what `uv run` installs (uv.toml, setup.* and .venv too, even absent) and the scripts
    it starts on the host.

    When sophon's checkout is the workspace, a confined command could otherwise rewrite a module
    sophon imports later, and the host would run it. These stay read-only in every layer.
    """
    package = Path(__file__).resolve().parents[2]  # src/ in a checkout, the package when installed
    paths = [package, Path(sys.prefix), Path(sys.base_prefix)]
    if (package.parent / "pyproject.toml").is_file():
        names = ("scripts", "pyproject.toml", "uv.lock", ".python-version", "uv.toml", "setup.py", "setup.cfg", ".venv")
        paths += [package.parent / name for name in names]
    return tuple(dict.fromkeys(_on_disk(path) for path in paths))


def _own_links() -> tuple[str, ...]:
    """The venv and checkout entries that are links, by their own path: Seatbelt protects the
    link itself, or a command could point it at a venv of its own for the next `uv run`."""
    package = Path(__file__).resolve().parents[2]
    names = (".venv", "pyproject.toml", "uv.lock", "scripts", ".sophon")
    paths = [Path(sys.prefix), *(package.parent / name for name in names)]
    links = [os.path.join(_on_disk(path.parent), path.name) for path in paths if path.is_symlink()]
    return tuple(dict.fromkeys(links))


def _own_policy() -> tuple[str, ...]:
    """sophon's own .sophon folder in a checkout: the user's policy, spending caps and memory. It is
    not at the workspace root when a folder around the checkout is opened, so the rule for the
    workspace's .sophon does not reach it."""
    root = Path(__file__).resolve().parents[3]
    return (_on_disk(root / ".sophon"),) if (root / "pyproject.toml").is_file() else ()


_OWN_CODE = _own_code()
_OWN_LINKS = _own_links()
_OWN_POLICY = _own_policy()
# What `python -m sophon...` started in the workspace would import before the installed package.
_SHADOWING = ("sophon", "sophon.py", "sophon.pyc")
_SECRET_WORDS = frozenset(
    {"KEY", "KEYS", "TOKEN", "TOKENS", "AUTH", "COOKIE", "PAT", "PATS", "PASS", "DSN", "PRIVATE", "JWT"}
)  # fmt: skip
# Anywhere in a name: PGPASSWORD, OPENAI_APIKEY, AZURE_STORAGE_CONNECTION_STRING.
_SECRET_PARTS = ("PASSWORD", "PASSWD", "SECRET", "APIKEY", "PASSPHRASE", "CREDENTIAL", "CONNECTION_STRING", "DATABASE_URL", "WEBHOOK")
# Values that are credentials whatever the name: URL userinfo (a proxy with user:pass) and the
# token formats of GitHub, GitLab, Hugging Face, OpenAI/Anthropic/Stripe, Slack, AWS, Google and
# npm, a JWT, and Slack and Discord webhook URLs (the URL is the credential).
_SECRET_VALUE = re.compile(
    r"://[^/\s@]+@|hooks\.slack\.com/services/|discord(?:app)?\.com/api/webhooks/"
    r"|^eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.|^npm_[A-Za-z0-9]{30,}"
    r"|^(?:gh[pousr]_|github_pat_|glpat-|hf_|sk-|sk_live_|rk_live_|xox[abprs]-)[A-Za-z0-9_-]{16,}"
    r"|^AKIA[0-9A-Z]{16}|^AIza[0-9A-Za-z_-]{30,}"
)
_SECRET_NAMES = frozenset(
    {"XAUTHORITY", "NETRC", "DBUS_SESSION_BUS_ADDRESS", "GPG_AGENT_INFO", "WSL_INTEROP", "DOCKER_HOST", "KUBECONFIG", "XDG_RUNTIME_DIR"}
)  # fmt: skip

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


def to_wsl_path(path: Path) -> str:
    text = str(path.resolve())
    if len(text) >= 2 and text[1] == ":":
        drive = text[0].lower()
        rest = text[2:].replace("\\", "/")
        if not rest.startswith("/"):
            rest = "/" + rest
        return f"/mnt/{drive}{rest}"
    return text.replace("\\", "/")


def _protected_in(workspace: Path, *, absent: bool = False) -> list[str]:
    """sophon's own code and policy inside the workspace. absent: also the paths that do not exist
    yet, for Seatbelt, which can deny creating them; a bind or a Landlock rule needs a path that
    exists."""
    root = _on_disk(workspace)
    if not absent:
        own = (*_OWN_CODE, *_OWN_POLICY)
        return [path for path in own if path.startswith(root + os.sep) and os.path.lexists(path)]
    return [path for path in (*_OWN_CODE, *_OWN_LINKS, *_OWN_POLICY) if path.startswith(root + os.sep)]


class SandboxRefused(ValueError):
    """The workspace is in a state the sandbox cannot protect."""


def bwrap_argv(
    inner: list[str],
    *,
    program: str,
    workspace: Path,
    cwd: Path,
    mode: str,
    path_map,
    binds: tuple[str, ...] = (),
    ro_binds: tuple[str, ...] = (),
    landlock_inside: bool = False,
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
    from the paths in keep, bound back read-only: no ~/.ssh, no browser profile, no other
    project. In read-only mode the emptied folders are read-only too. With env, the command
    starts from exactly that environment.
    """
    from integrations.shell.landlock import (
        READONLY_NAMES,
        is_hidden_name,
        linked_policy_folder,
    )

    writable = mode == "workspace-write"
    if writable:
        # bubblewrap binds a link's target. The link itself stays in a writable folder.
        if problem := linked_policy_folder(str(workspace)):
            raise SandboxRefused(problem)
        if os.path.lexists(workspace / ".sophon") and not (workspace / ".sophon").is_dir():
            raise SandboxRefused(".sophon in the workspace is not a folder")
        # The policy folder has to exist to be bound read-only, else harness.local.yaml could be created.
        (workspace / ".sophon").mkdir(exist_ok=True)
        if _protected_in(workspace) and not landlock_inside:
            # bubblewrap binds the workspace root writable. A new setup.py or setup.cfg there runs
            # on the host at the next `uv run`, and renaming a parent swaps the protected code.
            raise SandboxRefused(
                "sophon's own code is in this workspace and bubblewrap alone cannot keep new files"
                " out of it: use read-only, or Linux 6.7+ for Landlock"
            )
    ws = path_map(workspace)
    if home and _within(path_map(cwd), home) and not any(_within(path_map(cwd), p) for p in (ws, *keep)):
        raise SandboxRefused(f"the working directory {path_map(cwd)} is hidden in the sandbox: cd into the workspace")
    argv = [program, "--die-with-parent", "--new-session", "--unshare-all", "--ro-bind", "/", "/"]
    argv += ["--dev", "/dev", "--proc", "/proc", "--tmpfs", "/tmp", "--tmpfs", "/run"]
    emptied = (home, *(("/mnt",) if mnt else ())) if home else ()
    for path in emptied:
        argv += ["--tmpfs", path]
    for path in keep if home else ():
        argv += ["--ro-bind-try", path, path]  # only what exists
    if env is not None:
        argv.append("--clearenv")
        for name, value in env.items():
            argv += ["--setenv", name, value]
    argv += ["--bind" if writable else "--ro-bind", ws, ws]
    for entry in sorted(workspace.iterdir()):
        # Resolved only when bound: a link loop elsewhere at the root must not stop every command.
        if is_hidden_name(entry.name) and entry.is_file():
            argv += ["--ro-bind", "/dev/null", path_map(entry)]
        elif writable and entry.name in READONLY_NAMES:
            argv += ["--ro-bind", path_map(entry), path_map(entry)]
    if writable:
        for path in _protected_in(workspace):
            argv += ["--ro-bind", path_map(Path(path)), path_map(Path(path))]
    for path in binds:
        argv += ["--bind", path, path]
    for path in ro_binds:
        argv += ["--ro-bind", path, path]
    if not writable:
        for path in emptied:  # last: every mount point inside them exists by now
            argv += ["--remount-ro", path]
    return [*argv, "--chdir", path_map(cwd), *inner]


def _within(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip("/") + "/")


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


def wsl_distro() -> str:
    return os.environ.get("SOPHON_WSL_DISTRO", "").strip() or "Debian"


def _wsl_bwrap_available() -> bool:
    cached = getattr(_wsl_bwrap_available, "cached", None)
    if cached is not None:
        return bool(cached)
    try:
        proc = subprocess.run(
            ["wsl.exe", "-d", wsl_distro(), "--", "test", "-x", _WSL_BWRAP],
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


def windows_confined_argv(
    command: str, *, workspace: Path, cwd: Path, mode: str, backend: str = "auto"
) -> list[str] | str:
    if backend not in ("auto", "bwrap"):
        return f"error: sandbox unavailable (backend {backend!r} is not available from Windows; use auto or bwrap)"
    distro = wsl_distro()
    if not _wsl_bwrap_available():
        return (
            f"error: sandbox unavailable (no bubblewrap in WSL distro {distro!r}:"
            f" wsl -d {distro} -- sudo apt install bubblewrap, or set SOPHON_WSL_DISTRO)"
        )
    home, login_path = wsl_login(distro)
    if not home:
        return f"error: sandbox unavailable (cannot find the home directory in WSL distro {distro!r})"
    path = _wsl_path(home, login_path)
    try:
        # Not a login shell: with the home directory emptied there is no profile to read.
        inner = bwrap_argv(
            ["bash", "-c", command], program=_WSL_BWRAP, workspace=workspace, cwd=cwd, mode=mode,
            path_map=to_wsl_path, home=home, env=_wsl_env(home, path),
            keep=_wsl_keep(home, path, workspace),
        )  # fmt: skip
    except (SandboxRefused, OSError, RuntimeError) as exc:
        return f"error: sandbox unavailable ({exc})"
    return wsl_exec_argv(distro, inner)


def wsl_login(distro: str) -> tuple[str, str]:
    """HOME and PATH of a login shell in the WSL distro, asked once per distro. ("", "") when
    the home directory cannot be found; that is asked again next time. A profile that prints
    something of its own does not shift the answer: it is read after a marker line."""
    cache: dict[str, tuple[str, str]] = wsl_login.__dict__.setdefault("cache", {})
    if distro in cache:
        return cache[distro]
    try:
        proc = subprocess.run(
            ["wsl.exe", "-d", distro, "--exec", "bash", "-lc", f'printf "\\n{_LOGIN_MARK}\\n%s\\n%s\\n" "$HOME" "$PATH"'],
            capture_output=True, text=True, timeout=15, check=False,
        )  # fmt: skip
        lines = (proc.stdout or "").splitlines() if proc.returncode == 0 else []
    except (OSError, subprocess.TimeoutExpired):
        lines = []
    after = lines[len(lines) - lines[::-1].index(_LOGIN_MARK) :] if _LOGIN_MARK in lines else []
    home, path = (after + ["", ""])[:2]
    if not home.startswith("/") or home.rstrip("/") == "":
        return "", ""
    cache[distro] = (home.rstrip("/"), path)
    return cache[distro]


_LOGIN_MARK = "--sophon-login--"
_WSL_SYSTEM_PATH = ("/usr/local/sbin", "/usr/local/bin", "/usr/sbin", "/usr/bin", "/sbin", "/bin")


def _posix(path: str) -> str:
    """A WSL path in one spelling: //mnt, /home//u, ~/ and /home/u/. all reach the same folder, and
    the checks below compare text. Relative paths stay as they are, to be left out."""
    if not path.startswith("/"):
        return path
    return posixpath.normpath("/" + path.lstrip("/"))


def _wsl_path(home: str, login_path: str) -> list[str]:
    """The login shell's PATH without relative entries and the Windows directories WSL appends
    (they are hidden in there). The usual tool folders when the login shell did not answer."""
    entries = [_posix(e) for e in login_path.split(":")]
    entries = [e for e in entries if e.startswith("/") and not _within(e, "/mnt")]
    if not entries:
        entries = [f"{home}/.local/bin", f"{home}/.cargo/bin", f"{home}/go/bin", *_WSL_SYSTEM_PATH]
    return list(dict.fromkeys(entries))


def _wsl_env(home: str, path: list[str]) -> dict[str, str]:
    """What a confined command starts with under WSL. The login shell has read the real
    ~/.profile, and of what that exports only PATH comes along."""
    return {"HOME": home, "PATH": ":".join(path), "LANG": "C.UTF-8", "TERM": "dumb"}


def _wsl_keep(home: str, path: list[str], workspace: Path) -> tuple[str, ...]:
    """What comes back into the emptied WSL home: the tool folders and git config Landlock
    allows, PATH entries in home, SOPHON_SANDBOX_READ, and a git worktree's folders.

    Links cannot be checked from Windows, so nothing named on a Windows drive comes back: a
    project opened in workspace-write could hold a link to a host file there. The exception is a
    git worktree's folders, which git needs. The WSL home is safe: the sandbox never writes it.
    A link in it that points into /mnt is followed, though: it is the user's own.
    """
    from integrations.shell.landlock import HOME_CONFIG, TOOL_HOMES

    home = _posix(home)
    named = [f"{home}/{rel}" for rel in (*TOOL_HOMES, *HOME_CONFIG)]
    named += [e for e in map(_posix, path) if _within(e, home) and e != home]
    for entry in (e.strip() for e in os.environ.get("SOPHON_SANDBOX_READ", "").split(os.pathsep)):
        entry = _posix(home + entry[1:] if entry == "~" or entry.startswith("~/") else entry)
        # Not on a Windows drive, and not the home or above it: that would undo the emptying.
        if entry.startswith("/") and not _within(entry, "/mnt") and not _within(home, entry):
            named.append(entry)
    named += _git_dirs(workspace, to_wsl_path)
    return tuple(dict.fromkeys(named))


def _git_dirs(workspace: Path, path_map) -> tuple[str, ...]:
    """A git worktree's folders outside the workspace, which an emptied home would hide."""
    from integrations.shell.landlock import worktree_git_dirs

    return tuple(path_map(Path(path)) for path in worktree_git_dirs(str(workspace)))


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


def landlock_argv(
    command: str, *, workspace: Path, mode: str, tmp: str = "", root_create: bool = False
) -> list[str]:
    """Launcher argv. It restricts itself and then execs the shell, so no preexec_fn is involved.

    root_create lets the command create plain entries at the workspace root. Only sound under
    bubblewrap, which keeps the protected names read-only: see linux_confined_argv.
    """
    shell = os.environ.get("SHELL") or shutil.which("bash") or "/bin/sh"
    argv = [_INTERPRETER, "-I", "-S", "-c", _LAUNCHER_SOURCE, "--mode", mode, "--workspace", str(workspace.resolve())]
    if tmp:
        argv += ["--tmp", tmp]
    if root_create:
        argv += ["--root-create", "allow"]
    for path in _protected_in(workspace):
        argv += ["--protect", path]
    if sys.prefix != sys.base_prefix:
        # The launcher runs with -S and cannot see this venv. Without it, the venv's python fails inside.
        argv += ["--read", sys.prefix]
    for extra in _sandbox_read():
        argv += ["--read", extra]
    return [*argv, "--", shell, "-c", command]


def choose_layers(
    want: str, *, bwrap: bool, landlock: bool, interop: bool, why_not: str = ""
) -> tuple[str, ...] | str:
    """Which confinement layers to stack for a profile backend, or why none can be used.

    auto and bwrap stack Landlock inside bubblewrap when both are there. landlock runs alone.
    A wanted backend that is missing is an error, never a quiet downgrade. why_not says why
    Landlock cannot run, when that is known.
    """
    if want == "seatbelt":
        return "error: sandbox unavailable (backend seatbelt is the macOS sandbox; use auto, bwrap or landlock here)"
    if want == "bwrap" or (want == "auto" and bwrap):
        if not bwrap:
            return "error: sandbox unavailable (profile wants bubblewrap: sudo apt install bubblewrap)"
        return ("bwrap", "landlock") if landlock else ("bwrap",)
    if want not in ("auto", "landlock"):
        return f"error: sandbox unavailable (backend {want!r} is not a confined shell backend)"
    if not landlock:
        if want == "landlock":
            return f"error: sandbox unavailable (profile wants Landlock: {why_not or 'needs ABI 4 and a local filesystem'})"
        return f"error: sandbox unavailable ({why_not or _NO_BACKEND})"
    if interop:
        return (
            "error: sandbox unavailable (this WSL distro can start Windows programs and Landlock"
            " alone cannot stop that: install bubblewrap or set [interop] enabled=false in /etc/wsl.conf)"
        )
    return ("landlock",)


def _linux_layers(workspace: Path, backend: str) -> tuple[str, ...] | str:
    """The layers a Linux shell backend stacks for this workspace, or why none can be used."""
    bwrap = trusted_bwrap() if sys.platform.startswith("linux") else None
    problem = launcher_problem(workspace)
    try:
        usable = not problem and landlock_usable(workspace)
    except SandboxRefused as exc:
        return f"error: sandbox unavailable ({exc})"
    if problem and (not bwrap or landlock_supported()):
        # Not bubblewrap alone in silence: that drops the read allow-list, and ~/.ssh with it.
        return f"error: sandbox unavailable ({problem})"
    return choose_layers(
        backend,
        bwrap=bool(bwrap),
        landlock=usable,
        interop=wsl_interop_enabled(),
        why_not=problem,
    )


def root_create_route(*, workspace: Path, backend: str, requested: bool, explicit: bool) -> str:
    """What a workspace-write command's root_create comes to on this machine.

    "layered": bubblewrap with Landlock, so allow applies. "fallback": the default allow cannot
    apply (Landlock alone), so the command runs strict and says so. "refused": an explicit allow
    that cannot apply, which linux_confined_argv reports as an error. "off": strict was asked for,
    or the route does not use the flag (bubblewrap alone already allows new entries, Seatbelt and
    Windows too).
    """
    if not requested or not sys.platform.startswith("linux"):
        return "off"
    layers = _linux_layers(workspace, backend)
    if isinstance(layers, str) or "landlock" not in layers:
        return "off"
    if "bwrap" in layers:
        return "layered"
    return "refused" if explicit else "fallback"


def linux_confined_argv(
    command: str,
    *,
    workspace: Path,
    cwd: Path,
    mode: str,
    tmp: str = "",
    backend: str = "auto",
    root_create: bool = False,
) -> list[str] | str:
    """bubblewrap namespaces with Landlock inside, or what the profile's backend asks for.

    bubblewrap hides what Landlock cannot (pathname sockets, UDP, WSL interop). Landlock adds
    the read allow-list bubblewrap lacks.

    root_create lets a workspace-write command create new entries at the workspace root. Landlock
    cannot grant that without granting the write rights to every folder below the root, the
    protected ones included, so it is refused when Landlock runs alone. Under bubblewrap the
    protected names are bound read-only and the root guard removes new ones (root_guard.py).
    """
    bwrap = trusted_bwrap() if sys.platform.startswith("linux") else None
    layers = _linux_layers(workspace, backend)
    if isinstance(layers, str):
        return layers
    layered = "landlock" in layers
    if root_create and layered and "bwrap" not in layers:
        return "error: sandbox unavailable (root_create allow needs bubblewrap: Landlock alone would open the protected names too)"
    # bubblewrap alone has no read allow-list: it empties the home directory and /mnt instead,
    # and a login shell would read a profile that is not there.
    inner = (
        landlock_argv(command, workspace=workspace, mode=mode, tmp=tmp, root_create=root_create)
        if layered
        else ["bash", "-c", command]
    )
    if "bwrap" not in layers:
        return inner
    home = "" if layered else os.path.realpath(os.path.expanduser("~"))
    if home == "/":
        return "error: sandbox unavailable (the home directory is /, which bubblewrap alone cannot empty)"
    try:
        return bwrap_argv(
            inner,
            program=bwrap,
            workspace=workspace,
            cwd=cwd,
            mode=mode,
            path_map=lambda path: str(path.resolve()),
            binds=(tmp,) if tmp else (),
            ro_binds=_hidden_interpreter() if layered else (),
            landlock_inside=layered,
            home=home,
            mnt=os.path.isdir("/mnt"),
            keep=_home_binds(home, workspace) if home else (),
        )
    except (SandboxRefused, OSError, RuntimeError) as exc:
        # OSError: .sophon cannot be created. RuntimeError: a link loop where a bind needs the target.
        return f"error: sandbox unavailable ({exc})"


_NO_BACKEND = "needs bubblewrap, or Landlock ABI 4 with the workspace on a local filesystem"


def seatbelt_confined_argv(
    command: str,
    *,
    workspace: Path,
    cwd: Path,
    mode: str,
    tmp: str = "",
    backend: str = "auto",
    root_create: bool = False,
) -> list[str] | str:
    """sandbox-exec under the Seatbelt profile. On macOS every host shell backend runs on it: it has
    the read allow-list, the write rules and the closed network of all the Linux layers.

    root_create is not needed: Seatbelt already lets a workspace-write command create new entries
    at the root, and denies the protected names that do not exist yet. It is accepted so the
    callers can pass the same arguments on every platform."""
    from integrations.shell import seatbelt
    from integrations.shell.landlock import READONLY_NAMES, linked_policy_folder

    if backend not in ("auto", "bwrap", "landlock", "seatbelt"):
        return f"error: sandbox unavailable (backend {backend!r} is not a confined shell backend)"
    if not os.access(seatbelt.SANDBOX_EXEC, os.X_OK):
        return f"error: sandbox unavailable (no {seatbelt.SANDBOX_EXEC})"
    ws = _on_disk(workspace)
    if mode == "workspace-write" and linked_policy_folder(ws):
        return f"error: sandbox unavailable ({linked_policy_folder(ws)})"
    holder = next((path for path in _OWN_CODE if ws == path or ws.startswith(path + os.sep)), "")
    if mode == "workspace-write" and holder:
        return f"error: sandbox unavailable (the workspace is inside sophon's own code at {holder})"
    # Absent: a new one could not be told from the user's own, so creating it is denied.
    shadows = [os.path.join(ws, name) for name in _SHADOWING if not os.path.lexists(os.path.join(ws, name))]
    protect = (
        *(os.path.join(ws, name) for name in READONLY_NAMES),
        *_protected_in(workspace, absent=True),
        *shadows,
    )
    shell = os.environ.get("SHELL") or shutil.which("bash") or "/bin/sh"
    try:
        profile, defines = seatbelt.build(
            mode, workspace=ws, tmp=os.path.realpath(tmp) if tmp else "", reads=_seatbelt_reads(ws), protect=protect
        )
    except ValueError as exc:
        return f"error: sandbox unavailable ({exc})"
    return seatbelt.argv(profile, defines, [shell, "-c", command])


def _seatbelt_reads(workspace: str) -> tuple[str, ...]:
    """What a confined command may read besides the workspace, as Landlock has it: system folders,
    tool folders and PATH entries (none that hold home or the workspace), this interpreter and its
    venv, the git config files, SOPHON_SANDBOX_READ and a git worktree's folders. Each by its own
    spelling, for links such as /usr/bin/git's xcode_select_link, and by its real path.

    None that reaches into the workspace on its way: a command could make a link there point
    anywhere, and the next one would read it. The workspace rule covers what is really there."""
    from integrations.shell import seatbelt
    from integrations.shell.landlock import (
        HOME_CONFIG,
        _reaches_into,
        _tool_dirs,
        worktree_git_dirs,
    )

    home = os.path.realpath(os.path.expanduser("~"))
    named = [*seatbelt.READ_ROOTS, *_tool_dirs(workspace), sys.prefix, *_sandbox_read()]
    named += [os.path.join(home, rel) for rel in HOME_CONFIG] + worktree_git_dirs(workspace)
    paths: list[str] = []
    for path in (entry for entry in named if not _reaches_into(entry, workspace)):
        for spelling in (os.path.abspath(path), os.path.realpath(path)):
            if os.path.lexists(spelling) and spelling not in paths:
                paths.append(spelling)
    return tuple(paths)


def launcher_problem(workspace: Path) -> str:
    """Why the Landlock launcher cannot run for this workspace, or "" when it can.

    A confined command can write inside the workspace. An interpreter there could be replaced,
    and the next launcher would then run whatever was put in its place, before any rule holds.
    """
    root = str(workspace.resolve()).rstrip("/") + "/"
    for path in (_INTERPRETER, _INTERPRETER_HOME):
        if (path.rstrip("/") + "/").startswith(root):
            return f"python at {path} is inside the workspace, where a confined command could replace it"
    return ""


def _home_binds(home: str, workspace: Path) -> tuple[str, ...]:
    """What comes back, read-only, into the home directory and /mnt that bubblewrap alone empties:
    the tool folders and git config Landlock allows, this interpreter and its venv,
    SOPHON_SANDBOX_READ, PATH entries inside home, and a git worktree's folders.

    Each is bound by its real path, and only when nothing on the way there can be steered: a link
    that lies in home or leads into it, or a step into the workspace, is something a confined
    command may have planted (.venv/bin -> ~/.ssh) for the next one. A folder that holds the
    workspace (~/go for ~/go/src/proj) comes back as its other entries, never whole: the projects
    next to the workspace stay out.
    """
    from integrations.shell.landlock import HOME_CONFIG, TOOL_HOMES, worktree_git_dirs

    ws = os.path.realpath(workspace)
    named = [sys.prefix, sys.base_prefix, *_sandbox_read()]
    on_path = [e for e in os.environ.get("PATH", "").split(os.pathsep) if os.path.isabs(e)]
    tools = [os.path.join(home, rel) for rel in (*TOOL_HOMES, *HOME_CONFIG)]
    wanted = [e for e in named if _within(os.path.abspath(e), home) or _within(os.path.abspath(e), "/mnt")]
    wanted += [e for e in on_path if _within(os.path.abspath(e), home)]
    wanted += worktree_git_dirs(ws)
    kept: list[str] = []
    for path in [*tools, *wanted]:
        real = _unsteered(path, home, ws)
        if not real or real == home or not os.path.exists(real):
            continue
        if _within(ws, real):  # it holds the workspace
            if path not in tools:
                continue  # ~/code on PATH would bring back every project next to it
            first = os.path.relpath(ws, real).split(os.sep)[0]
            try:
                parts = [os.path.join(real, name) for name in sorted(os.listdir(real)) if name != first]
            except OSError:
                parts = []
        else:
            parts = [real]
        kept += [part for part in parts if _unsteered(part, home, ws) == part and part not in kept]
    return tuple(kept)


def _unsteered(path: str, home: str, workspace: str) -> str:
    """path's real location, or "" when a confined command could have changed where it leads:
    a link on the way that lies in home or points into it, or a step that reaches into the
    workspace (the workspace is bound as it is, so nothing in it needs keeping either)."""
    parts = os.path.abspath(path).split(os.sep)
    for end in range(2, len(parts) + 1):
        step = os.sep.join(parts[:end])
        real = os.path.realpath(step)
        if _within(real, workspace):
            return ""
        if os.path.islink(step) and (_within(os.path.realpath(os.path.dirname(step)), home) or _within(real, home)):
            return ""
    return os.path.realpath(path)


def _sandbox_read() -> list[str]:
    """SOPHON_SANDBOX_READ entries, ~ expanded. Relative ones are ignored: they would depend on
    where sophon was started."""
    entries = [os.path.expanduser(e.strip()) for e in os.environ.get("SOPHON_SANDBOX_READ", "").split(os.pathsep)]
    return [e for e in entries if os.path.isabs(e)]


def _hidden_interpreter() -> tuple[str, ...]:
    """The interpreter's home when it is under /tmp or /run, which bubblewrap replaces with an empty tmpfs."""
    folder = os.path.dirname(_INTERPRETER)
    paths = [_INTERPRETER_HOME] + ([] if folder.startswith(_INTERPRETER_HOME + "/") else [folder])
    return tuple(path for path in paths if path.startswith(("/tmp/", "/run/")))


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
        env = confined_env(workspace)  # the probe runs code from disk too: no secrets for it either
        code, output = popen_captured(probe, cwd=workspace, timeout_s=20, env=env, isolate=True)
        if code == 124:
            # A slow start says nothing about the filesystem: probe again next time. Falling back
            # to bubblewrap alone would drop the read allow-list without a word.
            raise SandboxRefused("the Landlock check timed out; run the command again")
        if code != 0:
            from integrations.shell.landlock import UNRULY_FILESYSTEMS, filesystem_type

            if filesystem_type(str(workspace)) not in UNRULY_FILESYSTEMS:
                # Only a Windows drive is an expected failure. Anything else (a shell outside the
                # read roots, as on NixOS) must not quietly drop the read allow-list.
                last = (output.strip().splitlines() or ["no output"])[-1]
                raise SandboxRefused(f"the Landlock check failed: {last}")
        cache[key] = code == 0
    return cache[key]


def landlock_supported() -> bool:
    if not sys.platform.startswith("linux"):
        return False  # elsewhere the Landlock syscall numbers mean something else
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
        keys.update(env_bootstrap.parse_dotenv_assignments(_read_small_text(path)))
    return keys


_DOTENV_MAX_BYTES = 1 << 20


def _read_small_text(path: Path) -> str:
    """A regular file's text, at most 1 MiB of it. "" for anything else.

    The workspace decides what a .env.* entry is: a link to /dev/zero filled memory without end
    and a FIFO blocked the read for good. Opened non-blocking, then checked on the open file.
    """
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    try:
        with os.fdopen(os.open(path, flags), "rb") as handle:
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                return ""
            data = handle.read(_DOTENV_MAX_BYTES)
    except OSError:
        return ""
    return data.decode("utf-8-sig", errors="replace")


def confined_env(workspace: Path, *, tmp: str = "") -> dict[str, str]:
    """Environment for a confined command.

    Hiding .env on disk is pointless while its values sit in the environment the command
    inherits. Drops what .env defines, names that look like credentials, and agent sockets.
    """
    dropped = _SECRET_NAMES | _dotenv_keys(workspace)
    env = {
        key: value
        for key, value in os.environ.items()
        if key not in dropped and not _looks_secret(key, value)
    }
    if tmp:
        env.update(TMPDIR=tmp, TMP=tmp, TEMP=tmp)
    return env


def _looks_secret(key: str, value: str) -> bool:
    name = key.upper()
    words = set(name.split("_"))
    if name.startswith("SSH_") or words & _SECRET_WORDS or any(part in name for part in _SECRET_PARTS):
        return True
    if "PWD" in words and name not in ("PWD", "OLDPWD"):
        return True  # MYSQL_PWD; PWD itself is the working directory
    return bool(_SECRET_VALUE.search(value))


def run_confined(
    command: str,
    *,
    workspace: Path,
    cwd: Path,
    mode: str,
    timeout_s: float,
    backend: str = "auto",
    root_create: bool = False,
) -> tuple[int, str]:
    """Run a shell command confined on Linux or macOS. Its scratch directory lives as long as the command."""
    darwin = sys.platform == "darwin"
    with tempfile.TemporaryDirectory(prefix="sophon-sbx-") as scratch:
        build = seatbelt_confined_argv if darwin else linux_confined_argv
        argv = build(
            command, workspace=workspace, cwd=cwd, mode=mode, tmp=scratch, backend=backend,
            root_create=root_create,
        )  # fmt: skip
        if isinstance(argv, str):
            return 1, argv
        env = confined_env(workspace, tmp=scratch)
        if darwin:
            # Not the host's cache: uv runs outside the sandbox would use what a command left there.
            env["UV_CACHE_DIR"] = os.path.join(scratch, "uv-cache")
            env["TMPPREFIX"] = os.path.join(scratch, "zsh")  # zsh's here-documents, else under /tmp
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
        stdout, stderr = communicate(proc, timeout_s, live_output_sink())
    except subprocess.TimeoutExpired:
        _kill(proc, group=isolate)
        return 124, f"error: command timed out after {timeout_s:.0f}s"
    except BaseException:
        # Ctrl-C reaches sophon only: an isolated command has its own session. Take it down too.
        _kill(proc, group=isolate)
        raise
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
