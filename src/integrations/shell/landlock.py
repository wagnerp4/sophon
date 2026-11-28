"""Landlock launcher: restrict this process, then exec the command.

Stdlib only, so a bare python3 can run it without the package on sys.path.
A command never starts unless the ruleset is in force.

usage: landlock.py --mode read-only|workspace-write --workspace DIR -- ARGV...
       landlock.py --abi
"""

from __future__ import annotations

import ctypes
import os
import stat
import sys

_SYS_CREATE_RULESET, _SYS_ADD_RULE, _SYS_RESTRICT_SELF = 444, 445, 446
_CREATE_RULESET_VERSION = 1
_RULE_PATH_BENEATH = 1
_PR_SET_NO_NEW_PRIVS = 38

EXECUTE, WRITE_FILE, READ_FILE, READ_DIR = 1 << 0, 1 << 1, 1 << 2, 1 << 3
REMOVE_DIR, REMOVE_FILE, MAKE_DIR, MAKE_REG = 1 << 4, 1 << 5, 1 << 7, 1 << 8
MAKE_SOCK, MAKE_FIFO, MAKE_SYM = 1 << 9, 1 << 10, 1 << 12
REFER, TRUNCATE = 1 << 13, 1 << 14  # ABI 2, ABI 3
_ABI1_RIGHTS = (1 << 13) - 1

READ = EXECUTE | READ_FILE | READ_DIR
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
MODES = ("read-only", "workspace-write")
EXIT_REFUSED = 126


class _RulesetAttr(ctypes.Structure):
    _fields_ = [("handled_access_fs", ctypes.c_uint64)]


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


def plan(mode: str, workspace: str) -> list[tuple[str, int]]:
    rules = [("/", READ)] + [
        (dev, READ_FILE | WRITE_FILE | TRUNCATE) for dev in DEVICES
    ]
    if mode == "workspace-write":
        rules.append((workspace, READ | WRITE))
    return rules


def _add_path_rule(ruleset: int, path: str, access: int) -> None:
    try:
        fd = os.open(path, os.O_PATH | os.O_CLOEXEC)
    except OSError:
        return  # a path that is not there grants nothing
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


def restrict(rules: list[tuple[str, int]]) -> None:
    """Apply the rules to this process and everything it starts. Irreversible."""
    abi = abi_version()
    if abi < 1:
        raise OSError("not supported by this kernel")
    handled = handled_fs(abi)
    attr = _RulesetAttr(handled)
    ruleset = _syscall(
        _SYS_CREATE_RULESET,
        ctypes.byref(attr),
        ctypes.c_size_t(ctypes.sizeof(attr)),
        ctypes.c_uint32(0),
    )
    try:
        for path, access in rules:
            _add_path_rule(ruleset, path, access & handled)
        if (
            ctypes.CDLL(None, use_errno=True).prctl(_PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0)
            != 0
        ):
            raise OSError(ctypes.get_errno(), "prctl(PR_SET_NO_NEW_PRIVS) failed")
        _syscall(_SYS_RESTRICT_SELF, ctypes.c_int(ruleset), ctypes.c_uint32(0))
    finally:
        os.close(ruleset)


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
        restrict(plan(mode, workspace))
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
