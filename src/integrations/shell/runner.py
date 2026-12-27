from __future__ import annotations

import base64
import logging
import os
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

from integrations.shell.live_output import RecentOutput, live_output_sink
from integrations.shell.output_prune import (
    max_age_days,
    max_total_bytes,
    prune_tool_output,
    remember_session_output,
)

_log = logging.getLogger(__name__)
_DEFAULT_TIMEOUT_S = 60.0
_MAX_OUTPUT_CHARS = 12_000


def shell_tools_enabled() -> bool:
    raw = os.environ.get("SOPHON_SHELL_TOOLS", "0").strip().lower()
    return raw not in ("", "0", "false", "no", "off")


def shell_timeout_s() -> float:
    raw = os.environ.get("SOPHON_SHELL_TIMEOUT_S", "").strip()
    if not raw:
        return _DEFAULT_TIMEOUT_S
    try:
        return max(1.0, float(raw))
    except ValueError:
        return _DEFAULT_TIMEOUT_S


_ELISION_RESERVE_CHARS = 300  # the elision marker and the saved path count toward the limit


def truncate_output(text: str, limit: int = _MAX_OUTPUT_CHARS, saved_to: str | None = None) -> str:
    """Head and tail of a long output with an elision marker. Failures print last, so the tail stays."""
    if len(text) <= limit:
        return text
    keep = limit - _ELISION_RESERVE_CHARS
    head = keep // 3
    tail = keep - head
    elided = len(text) - head - tail
    marker = f"\n… [{elided} chars elided; full output: {saved_to or 'not saved'}] …\n"
    return text[:head] + marker + text[len(text) - tail :]


def save_full_output(text: str, root: Path) -> Path:
    """Write a command's full output under <root>/.sophon/tool-output/ and return the path.
    The command's own scratch folder is removed when the command ends, so it cannot keep this."""
    from cli.key_prompt import (
        redact_secrets,  # lazy: the shell path does not load the CLI
    )

    directory = root / ".sophon" / "tool-output"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"shell-{time.time_ns()}.txt"
    path.write_text(redact_secrets(text), encoding="utf-8")
    remember_session_output(path)
    _prune_after_write(directory)
    return path


def _prune_after_write(directory: Path) -> None:
    """Keep the folder within its age and size limits. A failure here never hides the output."""
    try:
        prune_tool_output(
            directory, max_age_days=max_age_days(), max_total_bytes=max_total_bytes()
        )
    except OSError as exc:
        _log.warning("tool-output pruning failed in %s: %s", directory, exc)


@dataclass
class ShellResult:
    exit_code: int
    output: str
    cwd: Path
    handled_as_cd: bool = False


@dataclass
class ShellSession:
    cwd: Path = field(default_factory=Path.cwd)
    # The repo whose .sophon holds the policy files. None: the guard uses cwd.
    policy_root: Path | None = None
    install_policy_root: Path | None = None  # sophon's own folder, when policy_root is another repo

    def _fit(self, text: str) -> str:
        """Output as the model gets it: secrets redacted, a long one keeps its head and tail, and its full text is saved."""
        # Before any cut, so no secret survives in the head or tail. Lazy: the shell path
        # does not load the CLI.
        from cli.key_prompt import redact_secrets

        text = redact_secrets(text)
        if len(text) <= _MAX_OUTPUT_CHARS:
            return text
        root = Path(getattr(self, "sandbox_workspace", None) or self.cwd)
        try:
            saved = save_full_output(text, root)
        except OSError as exc:
            return truncate_output(text, saved_to=f"not saved ({exc.strerror or type(exc).__name__})")
        return truncate_output(text, saved_to=str(saved))

    def resolve_path(self, path: str | None) -> Path:
        raw = (path or "").strip().strip('"').strip("'")
        if not raw or raw in (".",):
            return self.cwd.resolve()
        target = Path(raw).expanduser()
        if not target.is_absolute():
            target = self.cwd / target
        return target.resolve()

    def change_directory(self, path: str | None) -> tuple[bool, str]:
        if path is None or str(path).strip() == "":
            self.cwd = Path.home().resolve()
            return True, str(self.cwd)
        target = self.resolve_path(path)
        if not target.is_dir():
            return False, f"not a directory: {target}"
        self.cwd = target
        return True, str(self.cwd)

    def handle_cd_command(self, command: str) -> ShellResult | None:
        parts = command.strip().split(maxsplit=1)
        if not parts or parts[0].lower() not in ("cd", "set-location"):
            return None
        arg = parts[1] if len(parts) > 1 else None
        ok, msg = self.change_directory(arg)
        if ok:
            return ShellResult(exit_code=0, output=f"cwd -> {msg}", cwd=self.cwd, handled_as_cd=True)
        return ShellResult(exit_code=1, output=msg, cwd=self.cwd, handled_as_cd=True)

    def run(self, command: str, *, timeout_s: float | None = None) -> ShellResult:
        timeout = shell_timeout_s() if timeout_s is None else max(1.0, float(timeout_s))
        limit = getattr(self, "sandbox_timeout_s", None)
        if limit:
            timeout = min(timeout, float(limit))  # a profile's limit caps every caller
        mode = str(getattr(self, "sandbox_mode", "full") or "full")
        if mode not in ("full", "vm", "read-only", "workspace-write"):
            return ShellResult(exit_code=1, output=f"error: sandbox unavailable (mode {mode!r})", cwd=self.cwd)
        if mode == "vm":
            return self._run_vm(command, timeout_s=timeout)
        if mode in ("read-only", "workspace-write"):
            # Never the host-side cd handler here: it would reveal whether a hidden folder exists.
            parts = command.strip().split(maxsplit=1)
            plain = not any(op in command for op in ("&&", "||", ";", "|", "&", "\n"))
            if parts and parts[0].lower() in ("cd", "set-location", "chdir") and plain:
                from integrations.shell.executor import confined_cd

                ok, message = confined_cd(self, parts[1] if len(parts) > 1 else None)
                return ShellResult(exit_code=0 if ok else 1, output=message, cwd=self.cwd, handled_as_cd=True)
            return self._run_sandboxed(command, timeout_s=timeout, mode=mode)
        cd = self.handle_cd_command(command)
        if cd is not None:
            return cd
        if sys.platform == "win32":
            return self._run_windows(command, timeout_s=timeout)
        return self._run_unix(command, timeout_s=timeout)

    def _run_vm(self, command: str, *, timeout_s: float) -> ShellResult:
        from integrations.shell.vm import VM_HOME, vm_exec

        vm_cwd = str(getattr(self, "vm_cwd", "") or VM_HOME)
        parts = command.strip().split(maxsplit=1)
        if parts and parts[0] == "cd":
            target = parts[1] if len(parts) > 1 else "~"
            code, output = vm_exec(f"cd {target} && pwd", cwd=vm_cwd, timeout_s=15, **self._vm_target())
            if code == 0 and output.strip():
                self.vm_cwd = output.strip().splitlines()[-1]
                return ShellResult(exit_code=0, output=f"vm cwd -> {self.vm_cwd}", cwd=self.cwd, handled_as_cd=True)
            return ShellResult(exit_code=code or 1, output=self._fit(output), cwd=self.cwd, handled_as_cd=True)
        code, output = vm_exec(command, cwd=vm_cwd, timeout_s=timeout_s, **self._vm_target())
        return ShellResult(exit_code=code, output=self._fit(output), cwd=self.cwd)

    def _vm_target(self) -> dict[str, str]:
        """Which VM the profile runs in, and the network it must have been booted with."""
        return {"net": str(getattr(self, "sandbox_net", "") or ""), "name": str(getattr(self, "sandbox_vm", "") or "")}

    def _run_sandboxed(self, command: str, *, timeout_s: float, mode: str) -> ShellResult:
        from integrations.shell.sandbox import (
            popen_captured,
            root_create_route,
            run_confined,
            windows_confined_argv,
        )

        workspace = Path(getattr(self, "sandbox_workspace", self.cwd) or self.cwd)
        backend = str(getattr(self, "sandbox_backend", "auto") or "auto")
        if sys.platform == "win32":
            argv = windows_confined_argv(command, workspace=workspace, cwd=self.cwd, mode=mode, backend=backend)
            if isinstance(argv, str):
                return ShellResult(exit_code=1, output=argv, cwd=self.cwd)
            code, output = popen_captured(argv, cwd=self.cwd, timeout_s=timeout_s, job=True)
            return ShellResult(exit_code=code, output=self._fit(output), cwd=self.cwd)
        route = "off"
        if mode == "workspace-write":
            route = root_create_route(
                workspace=workspace,
                backend=backend,
                requested=bool(getattr(self, "sandbox_root_create", False)),
                explicit=bool(getattr(self, "sandbox_root_create_explicit", False)),
            )
        # What the sandbox refuses at the root is what the refusal hint may describe.
        self.root_create_in_effect = route == "layered"
        notice = ""
        if route == "fallback":
            notice = self._root_create_notice()
        code, output = run_confined(
            command, workspace=workspace, cwd=self.cwd, mode=mode, timeout_s=timeout_s, backend=backend,
            root_create=route in ("layered", "refused"),
        )
        text = self._fit(output)
        output = f"{notice}\n{text}" if notice else text
        return ShellResult(exit_code=code, output=output, cwd=self.cwd)

    def _root_create_notice(self) -> str:
        """The one notice per session that a default allow ran strict here; "" after the first."""
        if getattr(self, "root_create_noticed", False):
            return ""
        self.root_create_noticed = True
        _log.warning("root_create allow is not kept on this route; the command runs strict")
        return (
            "harness: new entries at the project root are refused on this route. The profile's default"
            " root_create allow needs bubblewrap (sudo apt install bubblewrap), and Landlock alone cannot"
            " keep the protected names out, so this command runs strict. Set root_create: strict in the"
            " profile to hide this notice."
        )

    def _run_windows(self, command: str, *, timeout_s: float) -> ShellResult:
        shell = shutil.which("pwsh.exe") or shutil.which("powershell.exe")
        if shell:
            encoded = base64.b64encode(command.encode("utf-16le")).decode("ascii")
            argv = [shell, "-NoLogo", "-NoProfile", "-EncodedCommand", encoded]
        else:
            argv = ["cmd.exe", "/c", command]
        try:
            proc = subprocess.run(
                argv,
                cwd=str(self.cwd),
                text=True,
                encoding="utf-8",
                errors="replace",
                capture_output=True,
                check=False,
                timeout=timeout_s,
            )
        except subprocess.TimeoutExpired:
            return ShellResult(
                exit_code=124,
                output=self._fit(f"error: command timed out after {timeout_s:.0f}s"),
                cwd=self.cwd,
            )
        except Exception as exc:
            return ShellResult(exit_code=1, output=self._fit(f"error: {exc}"), cwd=self.cwd)
        output = (proc.stdout or "") + (proc.stderr or "")
        text = output.rstrip() if output.strip() else f"(exit {proc.returncode})"
        if not text.startswith("exit "):
            text = f"exit {proc.returncode}\n{text}"
        return ShellResult(
            exit_code=int(proc.returncode),
            output=self._fit(text),
            cwd=self.cwd,
        )

    def _run_unix(self, command: str, *, timeout_s: float) -> ShellResult:
        shell = os.environ.get("SHELL") or shutil.which("bash") or "/bin/sh"
        try:
            code, output = self._run_pty([shell, "-lc", command], timeout_s=timeout_s)
        except Exception as exc:
            return ShellResult(exit_code=1, output=self._fit(f"error: {exc}"), cwd=self.cwd)
        text = output.rstrip() if output.strip() else f"(exit {code})"
        if not text.startswith("exit "):
            text = f"exit {code}\n{text}"
        return ShellResult(exit_code=int(code), output=self._fit(text), cwd=self.cwd)

    def _run_pty(self, argv: list[str], *, timeout_s: float) -> tuple[int, str]:
        import pty
        import select
        import time

        master_fd, slave_fd = pty.openpty()
        try:
            proc = subprocess.Popen(
                argv,
                cwd=str(self.cwd),
                stdin=slave_fd,
                stdout=slave_fd,
                stderr=slave_fd,
                close_fds=True,
            )
            os.close(slave_fd)
            chunks: list[bytes] = []
            live = RecentOutput(live_output_sink())
            deadline = time.monotonic() + timeout_s
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    proc.kill()
                    try:
                        proc.wait(timeout=2)
                    except Exception:
                        pass
                    raise TimeoutError(f"command timed out after {timeout_s:.0f}s")
                ready, _, _ = select.select([master_fd], [], [], min(0.1, remaining))
                if master_fd in ready:
                    try:
                        data = os.read(master_fd, 4096)
                    except OSError:
                        data = b""
                    if data:
                        chunks.append(data)
                        live.feed(data)
                    else:
                        break
                live.tick()
                if proc.poll() is not None and not ready:
                    break
            return proc.wait(), b"".join(chunks).decode("utf-8", errors="replace")
        finally:
            try:
                os.close(master_fd)
            except OSError:
                pass
