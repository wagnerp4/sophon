from __future__ import annotations

import shutil
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, TextIO

from cli.host.session_log import TuiSessionLog


def copy_text_to_system_clipboard(text: str) -> bool:
    if not text:
        return False
    commands: list[list[str]] = []
    if sys.platform == "win32":
        clip = shutil.which("clip") or shutil.which("clip.exe")
        if clip:
            commands.append([clip])
    else:
        clip = shutil.which("clip.exe")
        if clip:
            commands.append([clip])
        wsl_clip = Path("/mnt/c/Windows/System32/clip.exe")
        if wsl_clip.is_file():
            commands.append([str(wsl_clip)])
        for unix in (
            ["wl-copy"],
            ["xclip", "-selection", "clipboard"],
            ["xsel", "--clipboard", "--input"],
            ["pbcopy"],
        ):
            if shutil.which(unix[0]):
                commands.append(unix)
    run_kwargs: dict = {
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "check": False,
    }
    if sys.platform == "win32":
        run_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    seen: set[str] = set()
    for cmd in commands:
        key = " ".join(cmd)
        if key in seen:
            continue
        seen.add(key)
        name = Path(cmd[0]).name.lower()
        payload = text.encode("utf-16") if name in ("clip", "clip.exe") else text.encode("utf-8")
        try:
            completed = subprocess.run(cmd, input=payload, **run_kwargs)
        except OSError:
            continue
        if completed.returncode == 0:
            return True
    if sys.platform.startswith("linux") and _copy_via_klipper(text):
        return True
    return False


# Linux caps a single argv string at MAX_ARG_STRLEN (128 KiB); stay below it.
_KLIPPER_MAX_BYTES = 120_000


def _copy_via_klipper(text: str) -> bool:
    """KDE Plasma fallback when wl-clipboard/xclip/xsel are not installed."""
    if len(text.encode("utf-8")) > _KLIPPER_MAX_BYTES:
        return False
    for tool in ("qdbus6", "qdbus", "qdbus-qt6", "qdbus-qt5"):
        exe = shutil.which(tool)
        if not exe:
            continue
        try:
            completed = subprocess.run(
                [exe, "org.kde.klipper", "/klipper", "setClipboardContents", text],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
                timeout=3,
            )
        except subprocess.TimeoutExpired:
            return False  # Klipper is unresponsive; do not block the UI on further variants
        except (OSError, ValueError):  # ValueError: text contains NUL, invalid in argv
            continue
        if completed.returncode == 0:
            return True
    return False


class TuiStderrSink:
    def __init__(self, session_log: TuiSessionLog | None = None) -> None:
        self._session_log = session_log
        self.encoding = "utf-8"

    def write(self, data: str) -> int:
        if data and self._session_log is not None:
            stripped = data.rstrip("\r\n")
            if stripped:
                try:
                    self._session_log.write("err", stripped)
                except ValueError:
                    pass
        return len(data)

    def flush(self) -> None:
        return None

    def isatty(self) -> bool:
        return False

    def __getattr__(self, name: str):
        return getattr(sys.__stderr__, name)


def redirect_logging_streams(sink: TextIO) -> list[tuple[object, TextIO]]:
    """Point logging handlers that write to the real terminal at sink.

    Returns (handler, old stream) pairs for restore_logging_streams.

    Libraries create their StreamHandler at import, before the TUI swaps sys.stderr,
    so their lines would otherwise land on top of the screen.
    """
    import logging

    terminals = (sys.__stderr__, sys.__stdout__)
    loggers = [logging.getLogger()]
    loggers += [
        logger
        for logger in logging.Logger.manager.loggerDict.values()
        if isinstance(logger, logging.Logger)
    ]
    moved: list[tuple[object, TextIO]] = []
    for logger in loggers:
        for handler in logger.handlers:
            if type(handler) is logging.StreamHandler and any(
                handler.stream is stream for stream in terminals
            ):
                moved.append((handler, handler.stream))
                handler.setStream(sink)
    return moved


def restore_logging_streams(moved: list[tuple[object, TextIO]]) -> None:
    """Undo redirect_logging_streams, e.g. when the TUI exits."""
    for handler, stream in moved:
        handler.setStream(stream)  # type: ignore[attr-defined]


@contextmanager
def capture_tui_stderr(session_log: TuiSessionLog | None = None) -> Iterator[TextIO]:
    previous = sys.stderr
    sink = TuiStderrSink(session_log)
    sys.stderr = sink  # type: ignore[assignment]
    try:
        yield previous
    finally:
        sys.stderr = previous
