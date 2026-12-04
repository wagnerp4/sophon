"""Drive a VM through QEMU's control socket: screenshots, keyboard, pointer, reset, monitor commands.

Nothing inside the guest takes part, so this works whatever state the guest is in. Stdlib only:
the VM script runs this file with the system python3, inside WSL when sophon runs on Windows.

    qmp.py SOCKET screenshot FILE
    qmp.py SOCKET type-b64 TEXT_BASE64
    qmp.py SOCKET key COMBO              ctrl+alt+f2, super+ret, esc
    qmp.py SOCKET click X Y [left|right|middle]
    qmp.py SOCKET reset
    qmp.py SOCKET hmp COMMAND...         savevm NAME, loadvm NAME, delvm NAME

Keys assume a US layout in the guest.
"""

from __future__ import annotations

import base64
import json
import os
import socket
import struct
import sys
import tempfile
import time

ABS_MAX = 0x7FFF  # QEMU's range for absolute pointer axes
KEY_DELAY_S = 0.012  # QEMU spaces queued key events 10 ms apart
TYPE_LIMIT = 2000

_SHIFTED = {
    "!": "1", "@": "2", "#": "3", "$": "4", "%": "5", "^": "6", "&": "7", "*": "8", "(": "9", ")": "0",
    "_": "minus", "+": "equal", "{": "bracket_left", "}": "bracket_right", "|": "backslash",
    ":": "semicolon", '"': "apostrophe", "~": "grave_accent", "<": "comma", ">": "dot", "?": "slash",
}  # fmt: skip
_PLAIN = {
    "-": "minus", "=": "equal", "[": "bracket_left", "]": "bracket_right", "\\": "backslash",
    ";": "semicolon", "'": "apostrophe", "`": "grave_accent", ",": "comma", ".": "dot", "/": "slash",
    " ": "spc", "\n": "ret", "\t": "tab",
}  # fmt: skip
_NAMED = {
    "ctrl": "ctrl", "control": "ctrl", "alt": "alt", "shift": "shift", "altgr": "alt_r",
    "super": "meta_l", "win": "meta_l", "meta": "meta_l", "mod4": "meta_l", "mod1": "alt",
    "enter": "ret", "return": "ret", "ret": "ret", "esc": "esc", "escape": "esc", "tab": "tab",
    "space": "spc", "spc": "spc", "backspace": "backspace", "delete": "delete", "del": "delete",
    "insert": "insert", "home": "home", "end": "end", "pgup": "pgup", "pageup": "pgup",
    "pgdn": "pgdn", "pagedown": "pgdn", "up": "up", "down": "down", "left": "left", "right": "right",
    "minus": "minus", "plus": "equal", "print": "print", "sysrq": "sysrq",
}  # fmt: skip


class QmpError(Exception):
    pass


def char_keys(char: str) -> list[str]:
    """The keys to hold for one character. Raises QmpError for one a US keyboard cannot type."""
    if len(char) == 1 and char.isascii():
        if char.isalpha():
            return ["shift", char.lower()] if char.isupper() else [char]
        if char.isdigit():
            return [char]
        if char in _PLAIN:
            return [_PLAIN[char]]
        if char in _SHIFTED:
            return ["shift", _SHIFTED[char]]
    raise QmpError(f"cannot type {char!r}: only US-keyboard characters")


def combo_keys(combo: str) -> list[str]:
    """ctrl+alt+f2 -> ["ctrl", "alt", "f2"]. Parts are key names, f1..f12, or single characters."""
    parts = [part.strip().lower() for part in combo.split("+")]
    if combo.endswith("++"):  # ctrl++ means ctrl and the plus key
        parts = parts[:-2] + ["plus"]
    keys: list[str] = []
    for part in parts:
        if part in _NAMED:
            keys.append(_NAMED[part])
        elif (
            len(part) in (2, 3)
            and part[0] == "f"
            and part[1:].isdigit()
            and 1 <= int(part[1:]) <= 12
        ):
            keys.append(part)
        elif len(part) == 1:
            keys.extend(char_keys(part))
        else:
            raise QmpError(f"unknown key {part!r} in {combo!r}")
    if not keys:
        raise QmpError("empty key combination")
    return keys


def png_size(path: str) -> tuple[int, int]:
    with open(path, "rb") as handle:
        head = handle.read(24)
    if len(head) < 24 or head[:8] != b"\x89PNG\r\n\x1a\n":
        raise QmpError(f"{path} is not a PNG")
    width, height = struct.unpack(">II", head[16:24])
    return width, height


def abs_axis(pixel: int, size: int) -> int:
    """Pixel position to QEMU's 0..0x7fff axis range."""
    if not 0 <= pixel < size:
        raise QmpError(f"{pixel} is outside 0..{size - 1}")
    return round(pixel * ABS_MAX / max(1, size - 1))


class Qmp:
    def __init__(self, path: str, timeout_s: float = 120.0) -> None:
        self.timeout_s = timeout_s
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(timeout_s)
        try:
            self.sock.connect(path)
        except OSError as exc:
            self.sock.close()
            raise QmpError(f"no control socket at {path}: {exc}") from exc
        self.stream = self.sock.makefile("rw", encoding="utf-8")
        try:
            self._message(time.monotonic() + timeout_s)  # greeting
            self.cmd("qmp_capabilities")
        except BaseException:
            self.close()
            raise

    def close(self) -> None:
        self.stream.close()
        self.sock.close()

    def _message(self, deadline: float) -> dict:
        if time.monotonic() > deadline:
            raise QmpError("no reply from QEMU in time")
        line = self.stream.readline()
        if not line:
            raise QmpError("QEMU closed the control socket")
        try:
            message = json.loads(line)
        except ValueError as exc:
            raise QmpError(
                f"QEMU sent something that is not JSON: {line[:80]!r}"
            ) from exc
        if not isinstance(message, dict):
            raise QmpError(f"QEMU sent something that is not an object: {line[:80]!r}")
        return message

    def cmd(self, name: str, **arguments: object) -> object:
        message: dict[str, object] = {"execute": name}
        if arguments:
            message["arguments"] = arguments
        self.stream.write(json.dumps(message) + "\n")
        self.stream.flush()
        deadline = (
            time.monotonic() + self.timeout_s
        )  # events alone do not keep this waiting
        while True:
            reply = self._message(deadline)
            if "error" in reply:
                error = reply["error"]
                raise QmpError(
                    str(error.get("desc", error) if isinstance(error, dict) else error)
                )
            if "return" in reply:  # anything else is an event
                return reply["return"]

    def screenshot(self, path: str) -> tuple[int, int]:
        self.cmd("screendump", filename=path, format="png")
        return png_size(path)

    def send_keys(self, keys: list[str]) -> None:
        self.cmd("send-key", keys=[{"type": "qcode", "data": key} for key in keys])
        time.sleep(
            KEY_DELAY_S * 2 * len(keys)
        )  # let QEMU's key queue drain: a full queue drops keys

    def type_text(self, text: str) -> int:
        if len(text) > TYPE_LIMIT:
            raise QmpError(f"text is longer than {TYPE_LIMIT} characters")
        strokes = [
            char_keys(char) for char in text
        ]  # reject the whole text before typing any of it
        for keys in strokes:
            self.send_keys(keys)
        return len(strokes)

    def click(self, x: int, y: int, button: str = "left") -> tuple[int, int]:
        if button not in ("left", "right", "middle"):
            raise QmpError("button must be left, right or middle")
        with tempfile.TemporaryDirectory(prefix="sophon-qmp-") as tmp:
            width, height = self.screenshot(os.path.join(tmp, "size.png"))
        move = [("x", abs_axis(x, width)), ("y", abs_axis(y, height))]
        self.cmd(
            "input-send-event",
            events=[{"type": "abs", "data": {"axis": a, "value": v}} for a, v in move],
        )
        for down in (True, False):
            time.sleep(0.05)
            self.cmd(
                "input-send-event",
                events=[{"type": "btn", "data": {"down": down, "button": button}}],
            )
        return width, height

    def hmp(self, line: str) -> str:
        return str(self.cmd("human-monitor-command", **{"command-line": line})).strip()


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print(__doc__.strip(), file=sys.stderr)
        return 2
    path, action, rest = argv[0], argv[1], argv[2:]
    qmp = None
    try:
        qmp = Qmp(path)
        if action == "screenshot" and len(rest) == 1:
            width, height = qmp.screenshot(rest[0])
            print(f"{width}x{height} {rest[0]}")
        elif action == "type-b64" and len(rest) == 1:
            print(
                f"typed {qmp.type_text(base64.b64decode(rest[0]).decode('utf-8'))} characters"
            )
        elif action == "key" and len(rest) == 1:
            keys = combo_keys(rest[0])
            qmp.send_keys(keys)
            print(f"pressed {'+'.join(keys)}")
        elif action == "click" and len(rest) in (2, 3):
            width, height = qmp.click(int(rest[0]), int(rest[1]), *rest[2:])
            print(f"clicked {rest[0]},{rest[1]} on a {width}x{height} display")
        elif action == "reset" and not rest:
            qmp.cmd("system_reset")
            print("reset")
        elif action == "hmp" and rest:
            print(qmp.hmp(" ".join(rest)))
        else:
            print(__doc__.strip(), file=sys.stderr)
            return 2
    except (QmpError, ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    finally:
        if qmp is not None:
            qmp.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
