"""shell_ls, shell_read, shell_cd and shell_pwd inside the active sandbox.

In a confined or vm profile these run as commands through the same runner as shell_exec, so
the model sees exactly what its sandbox sees: no host file the sandbox hides, and the VM's own
disk in vm mode. In full mode the tools stay host-side Python (tools.py), as before.
"""

from __future__ import annotations

import shlex
import sys
from pathlib import Path

from integrations.shell.runner import ShellSession, truncate_output

_READ_BYTES = 64_000
_TIMEOUT_S = 30.0


def is_confined(session: ShellSession) -> bool:
    # Anything but full: an unknown mode goes to the runner, which refuses it.
    return str(getattr(session, "sandbox_mode", "full") or "full") != "full"


def _vm(session: ShellSession) -> bool:
    return getattr(session, "sandbox_mode", "") == "vm"


def _arg(session: ShellSession, path: str) -> str:
    """Quote a path for the sandbox shell. Inside the VM, paths are the VM's own."""
    raw = (path or "").strip().strip('"').strip("'") or "."
    if _vm(session):
        return _vm_quote(raw)
    resolved = session.resolve_path(raw)
    if sys.platform == "win32":
        from integrations.shell.sandbox import to_wsl_path

        return shlex.quote(to_wsl_path(resolved))
    return shlex.quote(str(resolved))


def _vm_quote(path: str) -> str:
    """Quoted for the VM's shell, with a leading ~ left outside the quotes so it still expands."""
    if path == "~":
        return "~"
    if path.startswith("~/"):
        return "~/" + shlex.quote(path[2:])
    return shlex.quote(path)


def _run(session: ShellSession, script: str) -> tuple[int, str]:
    result = session.run(script, timeout_s=_TIMEOUT_S)
    return result.exit_code, result.output.strip()


def confined_pwd(session: ShellSession) -> str:
    if _vm(session):
        from integrations.shell.vm import VM_HOME

        return str(getattr(session, "vm_cwd", "") or VM_HOME)
    return str(session.cwd.resolve())


def confined_ls(session: ShellSession, path: str) -> str:
    target = _arg(session, path)
    code, out = _run(
        session,
        f"[ -d {target} ] || {{ echo 'error: not a directory: '{target}; exit 1; }}; ls -1Ap -- {target}",
    )
    if code != 0:
        return (
            out
            if out.startswith("error:")
            else f"error: {out or 'cannot list ' + path}"
        )
    entries = [line for line in out.splitlines() if line.strip()]
    entries.sort(key=lambda name: (not name.endswith("/"), name.lower()))
    return truncate_output("\n".join(entries) if entries else "(empty)")


def confined_read(session: ShellSession, path: str) -> str:
    target = _arg(session, path)
    script = f"[ -f {target} ] || {{ echo 'error: not a file: '{target}; exit 1; }}; head -c {_READ_BYTES} -- {target}"
    code, out = _run(session, script)
    if code != 0:
        return (
            out
            if out.startswith("error:")
            else f"error: {out or 'cannot read ' + path}"
        )
    return truncate_output(out)


def confined_cd(session: ShellSession, path: str | None) -> tuple[bool, str]:
    """Change directory only to a place the sandbox can enter."""
    if _vm(session):
        result = session.run(
            f"cd {_vm_quote((path or '').strip() or '~')}", timeout_s=_TIMEOUT_S
        )
        return result.exit_code == 0, result.output.strip()
    target = (
        Path.home().resolve()
        if not (path or "").strip()
        else session.resolve_path(path)
    )
    here = session.cwd
    try:
        # Probe from the workspace: a cwd the sandbox hides refuses every command, this one too.
        session.cwd = Path(getattr(session, "sandbox_workspace", here) or here)
        # The && keeps the runner from taking this as a cd of its own. Not "builtin cd": dash lacks it.
        code, out = _run(session, f"cd -- {_arg(session, str(target))} && echo ok")
        if code == 0 and out.endswith("ok"):
            # A folder bubblewrap alone empties (home, /mnt) can be entered but runs nothing.
            session.cwd = target
            code, out = _run(session, "echo ok")
    finally:
        session.cwd = here
    if code != 0 or not out.endswith("ok"):
        return False, f"not a directory the sandbox can enter: {target}"
    session.cwd = target
    return True, str(target)
