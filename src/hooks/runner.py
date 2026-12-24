"""Run one hook command: argv only, JSON on stdin, a hard timeout, bounded output.

The argv is run without a shell. A timeout kills the hook's whole process group, so a hook that
starts children does not leave them running. Output is kept to a fixed size; the rest is dropped.
"""

from __future__ import annotations

import os
import signal
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from hooks.config import HookSpec
from hooks.contract import HookResult, interpret

MAX_OUTPUT_BYTES = 64 * 1024
_POSIX = hasattr(os, "killpg")

# argv and env for the real process, after the session's sandbox has wrapped it. Returns an error
# message instead when the sandbox cannot be built; that counts as a failed hook run.
Confine = Callable[[list[str], Path], "tuple[list[str], dict[str, str] | None] | str"]


@dataclass(frozen=True)
class RawRun:
    exit_code: int | None
    stdout: str
    stderr: str
    timed_out: bool
    start_error: str
    duration_s: float


def run_hook(
    spec: HookSpec,
    stdin_text: str,
    *,
    cwd: Path,
    confine: Confine | None = None,
) -> HookResult:
    """Run one hook and say what it decided. Never raises for a hook's own misbehaviour."""
    started = time.monotonic()
    argv: list[str] = list(spec.argv)
    env: dict[str, str] | None = None
    if confine is not None:
        wrapped = _wrap(confine, argv, cwd)
        if isinstance(wrapped, str):
            return interpret(
                spec,
                exit_code=None,
                stdout="",
                stderr="",
                duration_s=0.0,
                start_error=wrapped,
            )
        argv, env = wrapped
    raw = _run_raw(argv, stdin_text, cwd=cwd, timeout_s=spec.timeout_s, env=env)
    return interpret(
        spec,
        exit_code=raw.exit_code,
        stdout=raw.stdout,
        stderr=raw.stderr,
        duration_s=round(time.monotonic() - started, 3),
        timed_out=raw.timed_out,
        start_error=raw.start_error,
    )


def _wrap(
    confine: Confine, argv: list[str], cwd: Path
) -> tuple[list[str], dict[str, str] | None] | str:
    try:
        return confine(argv, cwd)
    except (OSError, ValueError, RuntimeError) as exc:
        return f"sandbox unavailable ({exc.__class__.__name__})"


def _run_raw(
    argv: list[str],
    stdin_text: str,
    *,
    cwd: Path,
    timeout_s: float,
    env: dict[str, str] | None,
) -> RawRun:
    started = time.monotonic()
    try:
        proc = subprocess.Popen(
            argv,
            cwd=str(cwd),
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=_POSIX,
        )
    except (OSError, ValueError) as exc:
        return RawRun(None, "", "", False, f"{exc.__class__.__name__}: {exc}", 0.0)
    try:
        out, err = proc.communicate(stdin_text.encode("utf-8"), timeout=timeout_s)
    except subprocess.TimeoutExpired:
        _kill(proc)
        return RawRun(None, "", "", True, "", round(time.monotonic() - started, 3))
    except BaseException:
        # Ctrl-C reaches sophon, not the hook's own session: take the hook down before it propagates.
        _kill(proc)
        raise
    return RawRun(
        exit_code=int(proc.returncode),
        stdout=_decode(out),
        stderr=_decode(err),
        timed_out=False,
        start_error="",
        duration_s=round(time.monotonic() - started, 3),
    )


def _decode(data: bytes | None) -> str:
    if not data:
        return ""
    return data[:MAX_OUTPUT_BYTES].decode("utf-8", errors="replace")


def _kill(proc: subprocess.Popen) -> None:
    try:
        if _POSIX:
            os.killpg(proc.pid, signal.SIGKILL)
        else:
            proc.kill()
    except OSError:
        pass  # already gone
    try:
        proc.communicate(timeout=5)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        pass  # killed above; a process that still does not answer is left to the OS
