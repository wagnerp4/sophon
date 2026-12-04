"""Drive a VM through QEMU's control socket, from outside the guest. Stdlib only: the VM script
runs this file with the system python3.
"""

from __future__ import annotations

import json
import socket
import time


class QmpError(Exception):
    pass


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
