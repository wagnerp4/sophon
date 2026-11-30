from __future__ import annotations

import base64
import contextlib
import io
import json
import shlex
import socket
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from integrations.shell import qmp, vm

_PNG = (
    b"\x89PNG\r\n\x1a\n"
    + b"\x00\x00\x00\rIHDR"
    + (1280).to_bytes(4, "big")
    + (800).to_bytes(4, "big")
)


class FakeQemu:
    """A control socket that records commands. screendump writes a PNG header, `fail` names a command to refuse."""

    def __init__(self, folder: str, fail: str = "") -> None:
        self.path = str(Path(folder) / "qmp.sock")
        self.fail = fail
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
            self._answer(stream)

    def _answer(self, stream) -> None:
        stream.write(json.dumps({"QMP": {"version": {}}}) + "\n")
        stream.flush()
        for line in stream:
            message = json.loads(line)
            self.seen.append(message)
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
        with contextlib.redirect_stderr(io.StringIO()) as said:
            self.assertEqual(
                qmp.main([str(Path(self.folder.name) / "absent.sock"), "reset"]), 1
            )
        self.assertIn("error: no control socket", said.getvalue())


class DesktopVerbTests(unittest.TestCase):
    """vm_desktop turns a /vm verb into script arguments. The script itself is not run here."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name).resolve()
        self.calls: list[tuple] = []

    def run_verb(
        self, verb: str, rest: str = "", reply: tuple[int, str] = (0, "ok")
    ) -> tuple[int, str]:
        def control(
            *args: str, name: str = "", timeout_s: float = 0.0
        ) -> tuple[int, str]:
            self.calls.append((args, name, timeout_s))
            return reply[0], reply[1].replace("SHOT", args[-1])

        def shot(name: str = "", label: str = "") -> Path:
            return self.folder / "shots" / f"{name}-{label}.png"

        with (
            mock.patch.object(vm, "vm_control", control),
            mock.patch.object(vm, "shot_path", shot),
        ):
            return vm.vm_desktop(verb, rest, name="desk")

    def test_verbs_become_script_arguments(self) -> None:
        table = {
            ("type", "echo  hi > x"): ("type-b64", "ZWNobyAgaGkgPiB4"),
            ("key", "ctrl+alt+f2"): ("key", "ctrl+alt+f2"),
            ("click", "10 20"): ("click", "10", "20"),
            ("click", "10 20 right"): ("click", "10", "20", "right"),
            ("snapshot", "good"): ("snapshot", "good"),
            ("forget", "good"): ("forget", "good"),
            ("snapshots", ""): ("snapshots",),
        }
        for (verb, rest), args in table.items():
            self.assertEqual(self.run_verb(verb, rest), (0, "ok"))
            self.assertEqual(self.calls[-1], (args, "desk", vm.DESKTOP_VERBS[verb][1]))

    def test_screenshot_names_the_file_and_reports_its_size(self) -> None:
        self.assertEqual(
            self.run_verb("screenshot", reply=(0, "1280x800 SHOT"))[1],
            f"screenshot 1280x800: {self.folder / 'shots' / 'desk-.png'}",
        )
        self.assertTrue((self.folder / "shots").is_dir())
        code, output = self.run_verb(
            "screenshot", str(self.folder / "my shot"), reply=(0, "640x480 SHOT")
        )
        self.assertEqual(
            (code, output), (0, f"screenshot 640x480: {self.folder / 'my shot.png'}")
        )
        self.assertEqual(
            self.run_verb("screenshot", reply=(1, "error: VM is not running")),
            (1, "error: VM is not running"),
        )

    def test_reboot_and_restore_say_where_the_watchdog_screenshot_goes(self) -> None:
        shot = str(self.folder / "shots" / "desk-watchdog.png")
        self.assertEqual(
            self.run_verb("reboot", "--hard", reply=(1, "screen: SHOT")),
            (1, f"screen: {shot}"),
        )
        self.assertEqual(self.calls[-1][0], ("reboot", "--hard", "--shot", shot))
        self.run_verb("restore", "good")
        self.assertEqual(self.calls[-1][0], ("restore", "good", "--shot", shot))

    def test_bad_arguments_never_reach_the_script(self) -> None:
        bad = (
            ("key", ""),
            ("key", "a b"),
            ("click", "a b"),
            ("click", "1"),
            ("type", ""),
            ("restore", ""),
        )
        # The model writes these arguments. Anything a shell could act on is refused here already.
        bad += (
            ("key", "$(reboot)"),
            ("key", "a;b"),
            ("snapshot", "$(id)"),
            ("restore", "../x"),
            ("forget", "A"),
        )
        bad += (("click", "1 2 $(id)"), ("click", "1 2 up"))
        for verb, rest in bad + (
            ("reboot", "now"),
            ("snapshots", "x"),
            ("snapshot", "a b"),
            ("explode", ""),
        ):
            code, output = self.run_verb(verb, rest)
            self.assertEqual(code, 2, (verb, rest))
            self.assertTrue(
                output.startswith(("usage: /vm " + verb, "unknown verb")), output
            )
        self.assertEqual(self.calls, [])

    def test_from_windows_the_script_runs_without_an_outer_shell(self) -> None:
        with (
            mock.patch.object(vm.sys, "platform", "win32"),
            mock.patch.object(vm, "to_wsl_path", lambda path: "/mnt/c/s.sh"),
        ):
            argv = vm._argv("key", "$(reboot)", name="desk")
        self.assertEqual(
            argv[:6], ["wsl.exe", "-d", vm.wsl_distro(), "--exec", "bash", "-lc"]
        )
        script = base64.b64decode(argv[6].split()[2]).decode("utf-8")
        self.assertEqual(
            shlex.split(script),
            ["bash", "/mnt/c/s.sh", "--name", "desk", "key", "$(reboot)"],
        )

    def test_screenshots_default_to_the_untracked_data_folder(self) -> None:
        path = vm.shot_path("desk", "watchdog")
        self.assertEqual(path.parent.parts[-2:], ("data", "vm"))
        self.assertRegex(path.name, r"^desk-watchdog-\d{8}-\d{6}\.png$")
        self.assertRegex(vm.shot_path().name, r"^vm-\d{8}-\d{6}\.png$")


if __name__ == "__main__":
    unittest.main()
