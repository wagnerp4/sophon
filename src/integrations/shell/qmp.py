"""Drive a VM through QEMU's control socket: screenshots, reset, monitor commands.

Nothing inside the guest takes part, so this works whatever state the guest is in. Stdlib only:
the VM script runs this file with the system python3, inside WSL when sophon runs on Windows.

    qmp.py SOCKET screenshot FILE
    qmp.py SOCKET reset
    qmp.py SOCKET hmp COMMAND...         savevm NAME, loadvm NAME, delvm NAME
"""

from __future__ import annotations

import json
import socket
import struct
import sys


class QmpError(Exception):
    pass


def png_size(path: str) -> tuple[int, int]:
    with open(path, "rb") as handle:
        head = handle.read(24)
    if len(head) < 24 or head[:8] != b"\x89PNG\r\n\x1a\n":
        raise QmpError(f"{path} is not a PNG")
    width, height = struct.unpack(">II", head[16:24])
    return width, height


class Qmp:
    def __init__(self, path: str, timeout_s: float = 120.0) -> None:
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(timeout_s)
        try:
            self.sock.connect(path)
        except OSError as exc:
            self.sock.close()
            raise QmpError(f"no control socket at {path}: {exc}") from exc
        self.stream = self.sock.makefile("rw", encoding="utf-8")
        self.stream.readline()  # greeting
        self.cmd("qmp_capabilities")

    def close(self) -> None:
        self.stream.close()
        self.sock.close()

    def cmd(self, name: str, **arguments: object) -> object:
        message: dict[str, object] = {"execute": name}
        if arguments:
            message["arguments"] = arguments
        self.stream.write(json.dumps(message) + "\n")
        self.stream.flush()
        while True:
            line = self.stream.readline()
            if not line:
                raise QmpError("QEMU closed the control socket")
            reply = json.loads(line)
            if "error" in reply:
                raise QmpError(str(reply["error"].get("desc", reply["error"])))
            if "return" in reply:  # anything else is an event
                return reply["return"]

    def screenshot(self, path: str) -> tuple[int, int]:
        self.cmd("screendump", filename=path, format="png")
        return png_size(path)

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
