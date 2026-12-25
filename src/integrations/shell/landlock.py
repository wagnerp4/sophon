"""Landlock launcher: restrict this process, then exec the command.

Stdlib only, so a bare python3 can run it without the package on sys.path.
A command never starts unless the ruleset is in force.

usage: landlock.py --mode read-only|workspace-write --workspace DIR [--tmp DIR] [--read DIR]...
                   [--protect PATH]... [--root-create allow|strict]
                   [--connect PORT]... -- ARGV...
       landlock.py --abi

Reads are an allow-list: system directories, tool directories, the workspace. The rest of the
home directory is not readable. Rules attach to each top-level workspace entry, because Landlock
cannot carve a protected path out of a granted directory. The cost: by default a confined command
cannot create a new entry at the workspace root. --root-create allow grants the root the rights to
create and remove plain entries there; a rule on the root is inherited by everything below it, so
that is only safe under bubblewrap, which binds the protected names read-only (see sandbox.py).

From ABI 4, TCP connect and bind are denied and --connect opens one port. UDP is not covered.
From ABI 6, the command cannot signal processes outside, nor reach their abstract unix sockets.
Pathname unix sockets (docker.sock, an ssh agent, WSL interop) stay reachable: hide them with a
mount namespace.
"""

from __future__ import annotations

import ctypes
import errno
import os
import stat
import sys

_SYS_CREATE_RULESET, _SYS_ADD_RULE, _SYS_RESTRICT_SELF = 444, 445, 446
_CREATE_RULESET_VERSION = 1
_RULE_PATH_BENEATH, _RULE_NET_PORT = 1, 2
_PR_SET_NO_NEW_PRIVS = 38

EXECUTE, WRITE_FILE, READ_FILE, READ_DIR = 1 << 0, 1 << 1, 1 << 2, 1 << 3
REMOVE_DIR, REMOVE_FILE, MAKE_DIR, MAKE_REG = 1 << 4, 1 << 5, 1 << 7, 1 << 8
MAKE_SOCK, MAKE_FIFO, MAKE_SYM = 1 << 9, 1 << 10, 1 << 12
REFER, TRUNCATE = 1 << 13, 1 << 14  # ABI 2, ABI 3
_ABI1_RIGHTS = (1 << 13) - 1
NET_BIND_TCP, NET_CONNECT_TCP = 1 << 0, 1 << 1  # ABI 4
SCOPE_ABSTRACT_UNIX_SOCKET, SCOPE_SIGNAL = 1 << 0, 1 << 1  # ABI 6

READ = EXECUTE | READ_FILE | READ_DIR
# What --root-create adds on the workspace root: new files and folders, read back and rewritten
# (sed -i opens its temporary file read-write), and rename over one.
ROOT_CREATE = READ_FILE | MAKE_REG | MAKE_DIR | WRITE_FILE | TRUNCATE | REMOVE_FILE
WRITE = (
    WRITE_FILE
    | REMOVE_DIR
    | REMOVE_FILE
    | MAKE_DIR
    | MAKE_REG
    | MAKE_SOCK
    | MAKE_FIFO
    | MAKE_SYM
    | REFER
    | TRUNCATE
)
_FILE_RIGHTS = EXECUTE | WRITE_FILE | READ_FILE | TRUNCATE
DEVICES = ("/dev/null", "/dev/zero", "/dev/full", "/dev/random", "/dev/urandom")
SYSTEM_ROOTS = ("/usr", "/bin", "/sbin", "/lib", "/lib32", "/lib64", "/libx32", "/opt")
INFO_ROOTS = ("/etc", "/proc", "/sys")  # readable, not executable
# Named folders, not their parents: ~/.local/share/uv also holds uv's credentials/.
TOOL_HOMES = (
    ".local/bin", ".local/lib", ".local/share/uv/python", ".local/share/uv/tools", ".cargo/bin",
    ".cargo/registry", ".cargo/git", ".rustup", ".nvm", ".pyenv", ".bun", ".deno", "go",
)  # fmt: skip
# git dies on a config file it may not read. Named files: ~/.config/git also holds the plaintext
# store of git-credential-store (credentials).
HOME_CONFIG = (
    ".gitconfig",
    ".config/git/config",
    ".config/git/ignore",
    ".config/git/attributes",
)
# Workspace entries a confined command may read but never change: harness policy and state,
# and places where a write would run code outside the sandbox later (git hooks, agent settings).
READONLY_NAMES = (".sophon", ".git", ".claude", ".cursor", ".codex")
MODES = ("read-only", "workspace-write")
EXIT_REFUSED = 126


class _RulesetAttr(ctypes.Structure):
    _fields_ = [
        ("handled_access_fs", ctypes.c_uint64),
        ("handled_access_net", ctypes.c_uint64),
        ("scoped", ctypes.c_uint64),
    ]


class _NetPortAttr(ctypes.Structure):
    _fields_ = [("allowed_access", ctypes.c_uint64), ("port", ctypes.c_uint64)]


class _PathBeneathAttr(ctypes.Structure):
    _pack_ = 1
    _fields_ = [("allowed_access", ctypes.c_uint64), ("parent_fd", ctypes.c_int32)]


def _syscall(number: int, *args: object) -> int:
    # Arguments are ctypes objects. A bare Python int is passed as a C int and truncates pointers.
    libc = ctypes.CDLL(None, use_errno=True)
    libc.syscall.restype = ctypes.c_long
    result = libc.syscall(ctypes.c_long(number), *args)
    if result < 0:
        err = ctypes.get_errno()
        raise OSError(err, os.strerror(err))
    return int(result)


def abi_version() -> int:
    """Landlock ABI of the running kernel. 0 when Landlock is absent or disabled."""
    if not sys.platform.startswith("linux"):
        return 0
    try:
        return _syscall(
            _SYS_CREATE_RULESET,
            ctypes.c_void_p(0),
            ctypes.c_size_t(0),
            ctypes.c_uint32(_CREATE_RULESET_VERSION),
        )
    except OSError:
        return 0


def handled_fs(abi: int) -> int:
    """Every filesystem right this kernel can deny. Device ioctls (ABI 5) stay unhandled."""
    rights = _ABI1_RIGHTS
    if abi >= 2:
        rights |= REFER
    if abi >= 3:
        rights |= TRUNCATE
    return rights


def is_hidden_name(name: str) -> bool:
    """Secret files (.env, .env.local). Example and template files stay visible."""
    if name == ".env":
        return True
    return name.startswith(".env.") and not name.endswith(
        (".example", ".sample", ".template")
    )


def _home() -> str:
    return os.path.realpath(os.path.expanduser("~"))


def _tool_dirs(workspace: str = "") -> list[str]:
    home = _home()
    dirs = [os.path.join(home, rel) for rel in TOOL_HOMES] + [sys.base_prefix]
    keep_out = [home] + ([os.path.realpath(workspace)] if workspace else [])
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        if not os.path.isabs(entry):
            continue  # "." or an empty entry is the working directory, not a tool directory
        real = os.path.realpath(entry)
        # Not Windows drives under WSL, and nothing that would expose the home directory or the
        # workspace as a whole: a read rule on the workspace root would uncover its .env.
        covers = any(
            _fold(root + "/").startswith(_fold(real.rstrip("/") + "/"))
            for root in keep_out
        )
        # Nor an entry that reaches into the workspace (.venv/bin under uv run), however it is
        # spelled: a command can make it a link to ~/.ssh for the next one. The workspace's own
        # rules already cover a real folder there.
        inside = workspace and _reaches_into(entry, keep_out[-1])
        if not real.startswith("/mnt/") and not covers and not inside:
            dirs.append(real)
    return dirs


def _reaches_into(entry: str, workspace: str) -> bool:
    """Whether entry, or any folder on its way, resolves to the workspace or into it.

    Catches a linked spelling (~/ws -> data/ws) and an outside link that points in
    (~/tools/current -> <ws>/build), which the full path no longer shows once swapped.
    """
    parts = os.path.abspath(entry).split(os.sep)
    for end in range(2, len(parts) + 1):
        real = _fold(os.path.realpath(os.sep.join(parts[:end])))
        if real == _fold(workspace) or real.startswith(_fold(workspace) + "/"):
            return True
    return False


def _fold(path: str) -> str:
    """path as macOS compares names, ignoring case and Unicode normalization; elsewhere as is."""
    if sys.platform != "darwin":
        return path
    import unicodedata

    return unicodedata.normalize("NFD", path).casefold()


def _around(root: str, workspace: str) -> list[str]:
    """root as read roots that leave out the workspace and the way down to it.

    A rule on a folder that holds the workspace (~/go, /opt, a venv) covers the whole workspace,
    .env included. Such a root is replaced by its other entries, level by level.
    """
    real = os.path.realpath(root)
    if real == workspace:
        return []  # the workspace entries get their own rules
    if not workspace.startswith(real.rstrip("/") + "/"):
        inside = os.path.dirname(real) == workspace
        return [] if inside and is_hidden_name(os.path.basename(real)) else [root]
    paths, here = [], real
    for part in os.path.relpath(workspace, real).split(os.sep):
        try:
            names = os.listdir(here)
        except OSError:
            break
        paths += [os.path.join(here, name) for name in sorted(names) if name != part]
        here = os.path.join(here, part)
    # A sibling can be a link back to the workspace (~/go/current -> src/proj) or above it.
    return [path for path in paths if _clear_of(path, workspace)]


def _clear_of(path: str, workspace: str) -> bool:
    real = os.path.realpath(path)
    return not (
        real == workspace
        or f"{workspace}/".startswith(f"{real}/")
        or real.startswith(f"{workspace}/")
    )


def _entry_target(workspace: str, path: str) -> str:
    """Where a symlinked workspace entry leads, or "" when it leaves the workspace or is a secret.

    Git stores links: x -> /, x -> ../.. or x -> .env would otherwise grant reads on those.
    """
    try:
        # strict: a loop (x -> x/../.env) makes a non-strict realpath stop early, inside the workspace.
        real = os.path.realpath(path, strict=True)
    except OSError:
        return ""
    if not real.startswith(workspace + "/"):
        return ""
    parts = os.path.relpath(real, workspace).split(os.sep)
    return "" if any(is_hidden_name(part) for part in parts) else real


def _writable_except(path: str, protected: list[str]) -> list[tuple[str, int]]:
    """Write rights on path, except on the protected paths in it, which stay read-only.

    Landlock cannot take a right back below a granted folder, so a folder on the way to a
    protected path is read-only itself and its other entries are granted one by one.
    """
    inside = [p for p in protected if p == path or p.startswith(path + "/")]
    if not inside:
        return [(path, READ | WRITE)]
    if path in inside or os.path.islink(path) or not os.path.isdir(path):
        return [(path, READ)]
    rules = [(path, READ)]
    for name in sorted(os.listdir(path)):
        child = os.path.join(path, name)
        if not os.path.islink(child):  # a link in a read-only folder cannot be replaced
            rules += _writable_except(child, inside)
    return rules


def _small_file(path: str) -> str:
    """A short regular file's text, or "". Not following a link, never blocking on a FIFO."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError:
        return ""
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return ""  # .git is a folder outside a worktree
        return os.read(fd, 4096).decode("utf-8", "replace").strip()
    finally:
        os.close(fd)


def worktree_git_dirs(workspace: str) -> list[str]:
    """The git folders outside the workspace that a git worktree's .git file points to.

    Without them git fails in a worktree even in read-only. Granted only when the folders point
    back: the worktree's folder names this .git file, and the common folder lists that worktree.
    So a .git file that names ~/.ssh grants nothing.
    """
    dot_git = os.path.join(workspace, ".git")
    text = _small_file(dot_git)
    if not text.startswith("gitdir: "):
        return []
    try:
        gitdir = os.path.realpath(
            os.path.join(workspace, text[len("gitdir: ") :]), strict=True
        )
        back = os.path.realpath(
            os.path.join(gitdir, _small_file(os.path.join(gitdir, "gitdir")))
        )
        common = os.path.join(
            gitdir, _small_file(os.path.join(gitdir, "commondir")) or "."
        )
        common = os.path.realpath(common, strict=True)
        listed = os.path.realpath(
            os.path.join(common, "worktrees", os.path.basename(gitdir))
        )
    except (OSError, ValueError):
        return []
    if back != dot_git or listed != gitdir:
        return []
    return [path for path in (gitdir, common) if _clear_of(path, workspace)]


def linked_policy_folder(workspace: str) -> str:
    """The first READONLY_NAMES entry that is a link, or "".

    In workspace-write the link's target is protected but the link is not: a command can point it
    at a writable folder, or the target may already be one.
    """
    for name in READONLY_NAMES:
        if os.path.islink(os.path.join(workspace, name)):
            return f"{name} in the workspace is a link, which a confined command could replace"
    return ""


def plan(
    mode: str,
    workspace: str,
    *,
    tmp: str = "",
    extra_read: tuple[str, ...] = (),
    protect: tuple[str, ...] = (),
    root_create: bool = False,
) -> list[tuple[str, int]]:
    """protect: paths in the workspace that stay read-only, such as the code sophon runs from.
    root_create: the workspace root also gets ROOT_CREATE (workspace-write only)."""
    workspace = os.path.realpath(workspace)
    if mode == "workspace-write" and linked_policy_folder(workspace):
        raise ValueError(linked_policy_folder(workspace))
    rules = [(dev, READ_FILE | WRITE_FILE | TRUNCATE) for dev in DEVICES]
    for root in (*SYSTEM_ROOTS, *_tool_dirs(workspace), *extra_read):
        rules += [(path, READ) for path in _around(root, workspace)]
    for root in (*INFO_ROOTS, *(os.path.join(_home(), rel) for rel in HOME_CONFIG)):
        rules += [(path, READ_FILE | READ_DIR) for path in _around(root, workspace)]
    root_rights = READ_DIR
    if root_create and mode == "workspace-write":
        root_rights |= ROOT_CREATE
    rules.append((workspace, root_rights))
    for name in sorted(os.listdir(workspace)):
        path = os.path.join(workspace, name)
        if os.path.islink(path):
            # Granted through its target, read-only, and only when that stays inside.
            target = _entry_target(workspace, path)
            rules += [(target, READ)] if target else []
            continue
        if is_hidden_name(name) and not os.path.isdir(path):
            continue
        if mode == "workspace-write" and name not in READONLY_NAMES:
            rules += _writable_except(path, [os.path.realpath(p) for p in protect])
        else:
            rules.append((path, READ))
    rules += [(path, READ) for path in worktree_git_dirs(workspace)]
    if tmp:
        rules.append((tmp, READ | WRITE))
    return rules


def _open_rule_path(path: str, workspace: str) -> int:
    """An O_PATH fd for a planned rule path.

    plan() gives real paths. Inside the workspace a command (or one it left running) can swap a
    folder for a link before the rules apply, so each step there is opened without following a
    link. Outside it, nothing confined can write, and system links (/bin -> usr/bin) resolve.
    """
    flags = os.O_PATH | os.O_CLOEXEC | os.O_NOFOLLOW
    if not workspace or not path.startswith(workspace + "/"):
        return os.open(os.path.realpath(path), flags)
    fd = os.open(workspace, flags | os.O_DIRECTORY)
    try:
        for part in os.path.relpath(path, workspace).split(os.sep):
            step = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = step
            if stat.S_ISLNK(os.fstat(fd).st_mode):
                raise OSError(errno.ELOOP, f"{path} became a link after planning")
        return fd
    except BaseException:
        os.close(fd)
        raise


def _add_path_rule(ruleset: int, path: str, access: int, workspace: str = "") -> None:
    try:
        fd = _open_rule_path(path, workspace)
    except OSError:
        return  # a path that is not there, or no longer the planned one, grants nothing
    try:
        if not stat.S_ISDIR(os.fstat(fd).st_mode):
            access &= _FILE_RIGHTS
        if access:
            attr = _PathBeneathAttr(access, fd)
            _syscall(
                _SYS_ADD_RULE,
                ctypes.c_int(ruleset),
                ctypes.c_int(_RULE_PATH_BENEATH),
                ctypes.byref(attr),
                ctypes.c_uint32(0),
            )
    finally:
        os.close(fd)


def restrict(
    rules: list[tuple[str, int]], *, connect: tuple[int, ...] = (), workspace: str = ""
) -> None:
    """Apply the rules to this process and everything it starts. Irreversible."""
    abi = abi_version()
    if abi < 1:
        raise OSError("not supported by this kernel")
    handled = handled_fs(abi)
    net = NET_BIND_TCP | NET_CONNECT_TCP if abi >= 4 else 0
    scoped = SCOPE_ABSTRACT_UNIX_SOCKET | SCOPE_SIGNAL if abi >= 6 else 0
    attr = _RulesetAttr(handled, net, scoped)
    size = (
        8 if abi < 4 else 16 if abi < 6 else 24
    )  # a kernel rejects fields it does not know
    ruleset = _syscall(
        _SYS_CREATE_RULESET,
        ctypes.byref(attr),
        ctypes.c_size_t(size),
        ctypes.c_uint32(0),
    )
    try:
        for path, access in rules:
            _add_path_rule(ruleset, path, access & handled, workspace)
        for port in connect if net else ():
            port_attr = _NetPortAttr(NET_CONNECT_TCP, port)
            _syscall(
                _SYS_ADD_RULE,
                ctypes.c_int(ruleset),
                ctypes.c_int(_RULE_NET_PORT),
                ctypes.byref(port_attr),
                ctypes.c_uint32(0),
            )
        if (
            ctypes.CDLL(None, use_errno=True).prctl(_PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0)
            != 0
        ):
            raise OSError(ctypes.get_errno(), "prctl(PR_SET_NO_NEW_PRIVS) failed")
        _syscall(_SYS_RESTRICT_SELF, ctypes.c_int(ruleset), ctypes.c_uint32(0))
    finally:
        os.close(ruleset)


UNRULY_FILESYSTEMS = frozenset({"9p", "drvfs"})


def filesystem_type(path: str) -> str:
    """Filesystem type of the mount holding path, from /proc/self/mountinfo. "" when unknown."""
    try:
        with open("/proc/self/mountinfo", encoding="utf-8", errors="replace") as handle:
            mountinfo = handle.read()
        target = os.path.realpath(path)
    except (OSError, ValueError):
        return ""
    return mount_type(target, mountinfo)


def mount_type(target: str, mountinfo: str) -> str:
    """Type of the longest mount point holding target, an already resolved path."""
    target = target.rstrip("/") + "/"
    best, fstype = "", ""
    for line in mountinfo.splitlines():
        fields = line.split()
        if "-" not in fields or len(fields) < 5:
            continue
        rest = fields[fields.index("-") + 1 :]
        if not rest:
            continue  # a truncated line names no type
        point = (
            fields[4]
            .replace("\\040", " ")
            .replace("\\011", "\t")
            .replace("\\134", "\\")
        )
        prefix = point.rstrip("/") + "/"
        if target.startswith(prefix) and len(prefix) >= len(best):
            best, fstype = prefix, rest[0]
    return fstype


def _parse(args: list[str]) -> tuple[dict[str, list[str]], list[str]]:
    split = args.index("--")
    options: dict[str, list[str]] = {}
    for flag, value in zip(args[0:split:2], args[1:split:2]):
        options.setdefault(flag, []).append(value)
    return options, args[split + 1 :]


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args == ["--abi"]:
        print(abi_version())
        return 0
    try:
        options, command = _parse(args)
        mode, workspace = (
            options["--mode"][-1],
            os.path.realpath(options["--workspace"][-1]),
        )
        if mode not in MODES or not command or not os.path.isdir(workspace):
            raise ValueError(
                f"need --mode {'|'.join(MODES)}, --workspace DIR and a command"
            )
        fstype = filesystem_type(workspace)
        if fstype in UNRULY_FILESYSTEMS:
            # WSL drvfs (9p): a rule below the mount root never matches. A listing can still succeed
            # when the command starts inside the folder, so this is checked up front, not probed.
            raise OSError(f"rules do not hold on {fstype} (a Windows drive under WSL)")
        tmp = options.get("--tmp", [""])[-1]
        connect = tuple(int(port) for port in options.get("--connect", []))
        root_create = options.get("--root-create", ["strict"])[-1]
        if root_create not in ("allow", "strict"):
            raise ValueError("--root-create takes allow or strict")
        restrict(
            plan(
                mode,
                workspace,
                tmp=tmp,
                extra_read=tuple(options.get("--read", [])),
                protect=tuple(options.get("--protect", [])),
                root_create=root_create == "allow",
            ),
            connect=connect,
            workspace=workspace,
        )
        try:
            os.listdir(workspace)
        except OSError:
            raise OSError("rules do not hold on the workspace filesystem") from None
    except (KeyError, ValueError, OSError) as exc:
        print(f"error: sandbox unavailable (landlock: {exc})", file=sys.stderr)
        return EXIT_REFUSED
    try:
        os.execvp(command[0], command)
    except OSError as exc:
        print(f"error: cannot run {command[0]}: {exc}", file=sys.stderr)
        return 127
    return 0


if __name__ == "__main__":
    sys.exit(main())
