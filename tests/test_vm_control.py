from __future__ import annotations

import contextlib
import io
import json
import socket
import sys
import tempfile
import threading
import unittest
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from integrations.shell import qmp

_PNG = (
    b"\x89PNG\r\n\x1a\n"
    + b"\x00\x00\x00\rIHDR"
    + (1280).to_bytes(4, "big")
    + (800).to_bytes(4, "big")
)


class FakeQemu:
    """A control socket that records commands. screendump writes a PNG header, `fail` names a command
    to refuse. `odd` is the raw reply to every command after the handshake; "" sends events forever."""

    def __init__(self, folder: str, fail: str = "", odd: str | None = None) -> None:
        self.path = str(Path(folder) / "qmp.sock")
        self.fail = fail
        self.odd = odd
        self.seen: list[dict] = []
        self.server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.server.bind(self.path)
        self.server.listen(1)
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self) -> None:
        try:
            conn, _ = self.server.accept()
        except OSError:  # closed before anyone connected
            return
        with conn, conn.makefile("rw", encoding="utf-8") as stream:
            try:
                self._answer(stream)
            except OSError:  # the client gave up and closed
                pass

    def _answer(self, stream) -> None:
        stream.write(json.dumps({"QMP": {"version": {}}}) + "\n")
        stream.flush()
        for line in stream:
            message = json.loads(line)
            self.seen.append(message)
            if self.odd is not None and len(self.seen) > 1:
                while not self.odd:
                    stream.write(json.dumps({"event": "NOISE"}) + "\n")
                    stream.flush()
                stream.write(self.odd + "\n")
                stream.flush()
                continue
            if message["execute"] == "screendump":
                Path(message["arguments"]["filename"]).write_bytes(_PNG)
            stream.write(
                json.dumps({"event": "NOISE"}) + "\n"
            )  # events arrive between replies
            reply = (
                {"error": {"desc": "refused"}}
                if message["execute"] == self.fail
                else {"return": {}}
            )
            stream.write(json.dumps(reply) + "\n")
            stream.flush()

    def commands(self) -> list[str]:
        return [
            message["execute"] for message in self.seen[1:]
        ]  # without the handshake


class KeyTests(unittest.TestCase):
    def test_characters_map_to_us_keys(self) -> None:
        self.assertEqual(qmp.char_keys("a"), ["a"])
        self.assertEqual(qmp.char_keys("A"), ["shift", "a"])
        self.assertEqual(qmp.char_keys("7"), ["7"])
        self.assertEqual(qmp.char_keys("{"), ["shift", "bracket_left"])
        self.assertEqual(qmp.char_keys("~"), ["shift", "grave_accent"])
        self.assertEqual(
            [qmp.char_keys(c) for c in " \n\t"], [["spc"], ["ret"], ["tab"]]
        )
        for char in ("ü", "€", "\x1b", ""):
            with self.assertRaises(qmp.QmpError, msg=repr(char)):
                qmp.char_keys(char)

    def test_combinations(self) -> None:
        self.assertEqual(qmp.combo_keys("ctrl+alt+f2"), ["ctrl", "alt", "f2"])
        self.assertEqual(qmp.combo_keys("Super+Return"), ["meta_l", "ret"])
        self.assertEqual(qmp.combo_keys("alt+shift+q"), ["alt", "shift", "q"])
        self.assertEqual(qmp.combo_keys("ctrl++"), ["ctrl", "equal"])
        self.assertEqual(qmp.combo_keys("esc"), ["esc"])
        for combo in ("hyper+x", "f13", "ctrl+", "", "ctrl+ab"):
            with self.assertRaises(qmp.QmpError, msg=combo):
                qmp.combo_keys(combo)

    def test_pixels_scale_to_the_pointer_range(self) -> None:
        self.assertEqual(qmp.abs_axis(0, 1280), 0)
        self.assertEqual(qmp.abs_axis(1279, 1280), qmp.ABS_MAX)
        self.assertEqual(qmp.abs_axis(640, 1280), round(640 * qmp.ABS_MAX / 1279))
        for pixel in (-1, 1280):
            with self.assertRaises(qmp.QmpError):
                qmp.abs_axis(pixel, 1280)


class ClientTests(unittest.TestCase):
    def setUp(self) -> None:
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)

    def pair(self, fail: str = "") -> tuple[FakeQemu, qmp.Qmp]:
        fake = FakeQemu(self.folder.name, fail)
        self.addCleanup(fake.server.close)
        client = qmp.Qmp(fake.path)
        self.addCleanup(client.close)
        return fake, client

    def test_screenshot_reports_the_size_and_skips_events(self) -> None:
        fake, client = self.pair()
        target = str(Path(self.folder.name) / "shot.png")
        self.assertEqual(client.screenshot(target), (1280, 800))
        self.assertEqual(fake.seen[0]["execute"], "qmp_capabilities")
        self.assertEqual(
            fake.seen[1]["arguments"], {"filename": target, "format": "png"}
        )

    def test_typing_holds_shift_and_refuses_before_typing_anything(self) -> None:
        fake, client = self.pair()
        self.assertEqual(client.type_text("aB"), 2)
        held = [
            [key["data"] for key in message["arguments"]["keys"]]
            for message in fake.seen[1:]
        ]
        self.assertEqual(held, [["a"], ["shift", "b"]])
        with self.assertRaises(qmp.QmpError):
            client.type_text("ok ü")
        self.assertEqual(len(fake.seen), 3)

    def test_click_moves_then_presses_and_releases(self) -> None:
        fake, client = self.pair()
        self.assertEqual(client.click(1279, 0, "right"), (1280, 800))
        self.assertEqual(
            fake.commands(),
            ["screendump", "input-send-event", "input-send-event", "input-send-event"],
        )
        move, press, release = (
            message["arguments"]["events"] for message in fake.seen[2:]
        )
        self.assertEqual([event["data"]["value"] for event in move], [qmp.ABS_MAX, 0])
        self.assertEqual(
            press, [{"type": "btn", "data": {"down": True, "button": "right"}}]
        )
        self.assertFalse(release[0]["data"]["down"])

    def test_errors_from_qemu_and_a_missing_socket(self) -> None:
        _fake, client = self.pair(fail="system_reset")
        with self.assertRaisesRegex(qmp.QmpError, "refused"):
            client.cmd("system_reset")
        with self.assertRaisesRegex(qmp.QmpError, "no control socket"):
            qmp.Qmp(str(Path(self.folder.name) / "absent.sock"))

    def test_the_command_line_reports_a_missing_socket(self) -> None:
        with contextlib.redirect_stderr(io.StringIO()) as said:
            self.assertEqual(
                qmp.main([str(Path(self.folder.name) / "absent.sock"), "reset"]), 1
            )
        self.assertIn("error: no control socket", said.getvalue())

    def test_odd_replies_and_endless_events_end_in_an_error(self) -> None:
        for reply, expected in (
            ("[1]", "not an object"),
            ("nope", "not JSON"),
            (json.dumps({"error": "plain"}), "plain"),
        ):
            with self.subTest(reply=reply):
                fake = FakeQemu(self.folder.name, odd=reply)
                self.addCleanup(fake.server.close)
                client = qmp.Qmp(fake.path)
                self.addCleanup(client.close)
                with self.assertRaisesRegex(qmp.QmpError, expected):
                    client.cmd("system_reset")
                Path(fake.path).unlink()
        fake = FakeQemu(self.folder.name, odd="")  # nothing but events
        self.addCleanup(fake.server.close)
        client = qmp.Qmp(fake.path, timeout_s=0.3)
        self.addCleanup(client.close)
        with self.assertRaisesRegex(qmp.QmpError, "in time"):
            client.cmd("system_reset")


if __name__ == "__main__":
    unittest.main()
