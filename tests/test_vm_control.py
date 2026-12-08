from __future__ import annotations

import base64
import contextlib
import io
import json
import os
import shlex
import shutil
import signal
import socket
import subprocess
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
        # The client may give up and close, also while the stream flushes on close.
        try:
            with conn, conn.makefile("rw", encoding="utf-8") as stream:
                self._answer(stream)
        except OSError:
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


_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "sandbox-vm.sh"
_LOG_ARGS = '#!/bin/sh\necho "$(basename "$0") $*" >>"$CALLS"\n'


@unittest.skipUnless(shutil.which("bash") and sys.platform != "win32", "needs bash")
class ControlScriptTests(unittest.TestCase):
    """The script's screen, input and snapshot verbs against a 'running' VM: this process's pid,
    stubs for python3 (the control client), qemu-img and ssh. They log their arguments."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.vm_dir = Path(folder.name) / "vm"
        self.vm_dir.mkdir()
        (self.vm_dir / "disk.qcow2").write_text("")
        self.stubs = Path(folder.name) / "bin"
        self.stubs.mkdir()
        self.calls = Path(folder.name) / "calls"
        self.calls.write_text("")
        self.snapshots = (
            ""  # what `qemu-img snapshot -l` lists after its two header lines
        )
        self.env: dict[str, str] = {}
        for tool in ("python3", "ssh"):
            self.stub(tool, _LOG_ARGS + ("exit 255\n" if tool == "ssh" else ""))
        self.stub(
            "qemu-img",
            _LOG_ARGS + 'case "$*" in *" -l "*) printf "h\\nh\\n%s" "$SNAPS" ;; esac\n',
        )

    def stub(self, name: str, body: str) -> None:
        (self.stubs / name).write_text(body)
        (self.stubs / name).chmod(0o755)

    def stand_in(
        self, name: str, ignore_term: bool = False, seconds: int = 60
    ) -> subprocess.Popen:
        """A process called `name` (sleep under a symlink: macOS kills copied system binaries).
        It is this one's child and reaped at once, so `kill -0` sees it go, also under PID 1."""
        folder = self.stubs.parent / "stand-in"
        folder.mkdir(exist_ok=True)
        (folder / name).symlink_to(shutil.which("sleep"))
        trap = "trap '' TERM; " if ignore_term else ""
        proc = subprocess.Popen(
            ["sh", "-c", f"{trap}exec {shlex.quote(str(folder / name))} {seconds}"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        threading.Thread(target=proc.wait, daemon=True).start()
        self.addCleanup(proc.kill)
        return proc

    def boot(self, booted: str = "2222 full 2048 2 1") -> None:
        (self.vm_dir / "qemu.pid").write_text(str(os.getpid()))
        (self.vm_dir / "booted").write_text(booted + "\n")

    def run_script(self, *args: str) -> tuple[int, str, list[str]]:
        env = {
            **os.environ,
            "SOPHON_VM_DIR": str(self.vm_dir),
            "PATH": f"{self.stubs}{os.pathsep}{os.environ['PATH']}",
            "CALLS": str(self.calls),
            "SNAPS": self.snapshots,
            **self.env,
        }
        done = subprocess.run(
            ["bash", str(_SCRIPT), *args],
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        return (
            done.returncode,
            done.stdout + done.stderr,
            self.calls.read_text().splitlines(),
        )

    def test_input_goes_to_the_control_socket_of_a_vm_with_the_profiles_network(
        self,
    ) -> None:
        self.boot()
        code, _out, calls = self.run_script("--want-net", "full", "key", "esc")
        self.assertEqual(code, 0)
        client = _SCRIPT.parent / "../src/integrations/shell/qmp.py"
        self.assertEqual(
            calls, [f"python3 {client} {self.vm_dir / 'qmp.sock'} key esc"]
        )

    def test_a_vm_with_another_network_is_not_driven(self) -> None:
        self.boot()
        verbs = [
            ("type-b64", "aGk="),
            ("key", "esc"),
            ("click", "1", "2"),
            ("screenshot", "/x.png"),
        ]
        for verb in [*verbs, ("reboot",), ("restore", "good")]:
            self.snapshots = "1 good 0 B 2026-12-01 10:00:00 00:00:00.000\n"
            code, out, calls = self.run_script("--want-net", "none", *verb)
            self.assertEqual(code, 1, verb)
            self.assertIn(
                "runs with net=full but the profile wants net=none", out, verb
            )
            self.assertFalse(
                [call for call in calls if call.startswith(("python3", "ssh"))], verb
            )

    def test_click_needs_a_display_and_verbs_need_a_running_vm(self) -> None:
        self.assertIn("not running", self.run_script("key", "esc")[1])
        self.boot("2222 full 2048 2 0")
        self.assertIn("no pointer device", self.run_script("click", "1", "2")[1])
        self.assertIn(
            "--wait takes seconds", self.run_script("reboot", "--wait", "x")[1]
        )

    # The guest answers ssh with the boot ids listed in $BOOTS, one per call, then the last again.
    _SSH_BOOTS = (
        '#!/bin/sh\necho "ssh $*" >>"$CALLS"\n'
        'case "$*" in *boot_id*) n=$(($(cat "$BOOTS.n" 2>/dev/null || echo 0) + 1)); echo $n >"$BOOTS.n"\n'
        "  awk -v n=$n 'NR <= n {l = $0} END {print l}' \"$BOOTS\" ;; esac\n"
    )

    def boots(self, *ids: str) -> None:
        boots = self.vm_dir.parent / "boots"
        boots.write_text("\n".join(ids) + "\n")
        boots.with_name("boots.n").unlink(missing_ok=True)
        self.env["BOOTS"] = str(boots)
        self.stub("ssh", self._SSH_BOOTS)

    def test_reboot_waits_for_a_new_boot_and_reports_a_guest_that_stays_away(
        self,
    ) -> None:
        self.boot("2222 full 2048 2 0 ubuntu")
        (self.vm_dir / "serial.log").write_bytes(
            b"real line\n\xffnoise\n\xc2\x9b31mx\xc2\x9d0;t\x07\nguest \x1b[1mlast\x1b[0m line\n\n"
        )
        self.boots("old")  # the same boot answers: the reboot has not happened
        code, out, _calls = self.run_script("reboot", "--wait", "3")
        self.assertEqual(code, 1, out)
        self.assertIn("did not answer ssh within 3s", out)
        self.assertIn("guest last line", out)
        self.assertIn(
            "real line", out
        )  # one invalid byte does not hide the lines after it
        self.assertFalse(
            set(out) & {"\x1b", "\x07", "\x9b", "\x9d", "\ufffd"}, repr(out)
        )
        self.boots("old", "new")
        code, out, _calls = self.run_script("reboot", "--wait", "10")
        self.assertEqual(code, 0, out)
        self.assertIn("guest answers after", out)

    def test_a_failed_save_is_reported_and_another_network_never_reaches_ssh(
        self,
    ) -> None:
        self.boot()
        self.stub("python3", _LOG_ARGS + 'echo "Error: No space left on device"\n')
        code, out, _calls = self.run_script("snapshot", "fresh")
        self.assertEqual(code, 1)
        self.assertIn("No space left", out)
        self.assertNotIn("saved", out)
        self.calls.write_text("")
        code, out, calls = self.run_script("--want-net", "none", "snapshot", "fresh")
        self.assertEqual(code, 1, out)
        self.assertFalse(
            [call for call in calls if call.startswith(("ssh", "python3"))]
        )

    def test_a_disk_only_restore_stops_qemu_before_rolling_back(self) -> None:
        pid = str(self.stand_in("qemu-system-x86_64").pid)
        (self.vm_dir / "qemu.pid").write_text(pid)
        (self.vm_dir / "booted").write_text("2222 full 2048 2 0 ubuntu\n")
        self.snapshots = "1 good 0 B 2026-12-01 10:00:00 00:00:00.000\n"
        self.env["OLDPID"] = pid
        self.stub(
            "qemu-img",
            _LOG_ARGS + 'case "$*" in *" -l "*) printf "h\\nh\\n%s" "$SNAPS" ;;\n'
            '  *" -a "*) if kill -0 "$OLDPID" 2>/dev/null; then echo "rolled back under a running VM" >>"$CALLS"; fi ;;\nesac\n',
        )
        self.stub(  # boots: a new long-lived process in the pid file
            "qemu-system-x86_64",
            _LOG_ARGS
            + 'while [ $# -gt 0 ]; do [ "$1" = -pidfile ] && pidfile="$2"; shift; done\n'
            'sleep 30 >/dev/null 2>&1 &\necho $! >"$pidfile"\n',
        )
        self.boots("new")
        code, out, calls = self.run_script("restore", "good")
        self.addCleanup(_end, int((self.vm_dir / "qemu.pid").read_text()))
        self.assertEqual(code, 0, out)
        self.assertIn("booted again", out)
        self.assertNotIn("rolled back under a running VM", calls)
        self.assertTrue(
            any(call.startswith("qemu-img snapshot -a good") for call in calls), calls
        )

    def test_down_kills_a_qemu_that_ignores_term(self) -> None:
        proc = self.stand_in("qemu-system-x86_64", ignore_term=True)
        (self.vm_dir / "qemu.pid").write_text(str(proc.pid))
        self.env.update(SOPHON_VM_DOWN_WAIT="0", SOPHON_VM_STOP_GRACE="1")
        code, out, _ = self.run_script("down")
        self.assertEqual((code, out.strip()), (0, "stopped"))
        self.assertEqual(proc.wait(timeout=5), -signal.SIGKILL)
        self.assertFalse((self.vm_dir / "qemu.pid").exists())

    def test_down_gives_a_guest_that_powers_off_its_time(self) -> None:
        proc = self.stand_in("qemu-system-x86_64", ignore_term=True, seconds=1)
        (self.vm_dir / "qemu.pid").write_text(str(proc.pid))
        self.env.update(SOPHON_VM_DOWN_WAIT="5", SOPHON_VM_STOP_GRACE="0")
        self.assertEqual(self.run_script("down")[:2], (0, "stopped\n"))
        self.assertEqual(proc.wait(timeout=5), 0)  # ended by itself, not killed

    def test_a_stale_pid_of_another_program_is_never_signalled(self) -> None:
        proc = self.stand_in("editor", ignore_term=False)
        (self.vm_dir / "qemu.pid").write_text(str(proc.pid))
        self.env.update(SOPHON_VM_DOWN_WAIT="0", SOPHON_VM_STOP_GRACE="1")
        code, out, _ = self.run_script("down")
        self.assertEqual(code, 0, out)
        self.assertIn(f"pid {proc.pid} is not QEMU (a stale pid file): left alone", out)
        self.assertIsNone(proc.poll())
        self.assertFalse((self.vm_dir / "qemu.pid").exists())

    def test_a_snapshot_name_is_never_replaced_or_numeric(self) -> None:
        self.snapshots = "1 good 0 B 2026-12-01 10:00:00 00:00:00.000\n"
        code, out, calls = self.run_script("snapshot", "good")
        self.assertEqual(code, 1)
        self.assertIn("snapshot good exists: /vm forget good first", out)
        self.assertFalse([call for call in calls if " -d " in call or " -c " in call])
        for name in ("1", "1e1", "-x", "Good"):
            self.assertIn(
                "a lowercase letter", self.run_script("snapshot", name)[1], name
            )
        code, out, calls = self.run_script("snapshot", "better")
        self.assertEqual(
            (code, calls[-1]),
            (0, f"qemu-img snapshot -c better {self.vm_dir / 'disk.qcow2'}"),
        )
        self.assertIn("disk only, the VM is stopped", out)
        self.assertIn("good", self.run_script("snapshots")[1])


def _end(pid: int) -> None:
    with contextlib.suppress(ProcessLookupError):
        os.kill(pid, signal.SIGTERM)


class ArgvTests(unittest.TestCase):
    def test_from_windows_the_script_runs_without_an_outer_shell(self) -> None:
        with (
            mock.patch.object(vm.sys, "platform", "win32"),
            mock.patch.object(vm, "to_wsl_path", lambda path: "/mnt/c/s.sh"),
        ):
            argv = vm._argv("key", "$(reboot)", name="desk", net="none")
        self.assertEqual(
            argv[:6], ["wsl.exe", "-d", vm.wsl_distro(), "--exec", "bash", "-lc"]
        )
        script = base64.b64decode(argv[6].split()[2]).decode("utf-8")
        self.assertEqual(
            shlex.split(script),
            [
                "bash",
                "/mnt/c/s.sh",
                "--name",
                "desk",
                "--want-net",
                "none",
                "key",
                "$(reboot)",
            ],
        )


class DesktopVerbTests(unittest.TestCase):
    """vm_desktop turns a /vm verb into script arguments. The script itself is not run here."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name).resolve()
        self.calls: list[tuple] = []
        root = mock.patch(
            "utils.device.env_bootstrap.sophon_project_root", lambda: str(self.folder)
        )
        root.start()
        self.addCleanup(root.stop)

    def run_verb(
        self,
        verb: str,
        rest: str = "",
        reply: tuple[int, str] = (0, "ok"),
        write: bytes = b"",
    ) -> tuple[int, str, Path | None]:
        def control(
            *args: str, name: str = "", net: str = "", timeout_s: float = 0.0
        ) -> tuple[int, str]:
            self.calls.append((args, name, net, timeout_s))
            if write and "--shot" in args or write and args[0] == "screenshot":
                Path(args[-1]).write_bytes(write)
            return reply[0], reply[1].replace("SHOT", args[-1])

        with mock.patch.object(vm, "vm_control", control):
            return vm.vm_desktop(verb, rest, name="desk", net="none")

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
            self.assertEqual(self.run_verb(verb, rest), (0, "ok", None))
            self.assertEqual(
                self.calls[-1], (args, "desk", "none", vm.DESKTOP_VERBS[verb][1])
            )

    def test_screenshot_names_a_new_file_and_returns_it(self) -> None:
        code, output, image = self.run_verb(
            "screenshot", reply=(0, "1280x800 SHOT"), write=_PNG
        )
        self.assertEqual((code, output), (0, f"screenshot 1280x800: {image}"))
        self.assertEqual(image.parent, self.folder / "data" / "vm")
        again = self.run_verb("screenshot", reply=(0, "1280x800 SHOT"), write=_PNG)[2]
        self.assertNotEqual(again, image)  # each result keeps its own image
        named = self.run_verb(
            "screenshot",
            str(self.folder / "my shot"),
            reply=(0, "640x480 SHOT"),
            write=_PNG,
        )
        self.assertEqual(
            named,
            (
                0,
                f"screenshot 640x480: {self.folder / 'my shot.png'}",
                self.folder / "my shot.png",
            ),
        )
        kept = self.run_verb(
            "screenshot", str(self.folder / "my shot"), reply=(1, "error: no socket")
        )
        self.assertEqual(
            kept, (1, "error: no socket", None)
        )  # the old file stays, but is not this call's
        for folder in (f"{self.folder}/", str(self.folder)):
            example = Path(folder) / "shot.png"
            refusal = (
                f"error: {folder} is a folder: name a file in it, such as {example}"
            )
            self.assertEqual(self.run_verb("screenshot", folder)[:2], (2, refusal))
        self.assertEqual(
            self.run_verb("screenshot", str(self.folder / "typo" / "shot"))[:2],
            (2, f"error: no folder {self.folder / 'typo'}"),
        )
        self.assertFalse((self.folder / "typo").exists())
        failed = self.run_verb("screenshot", reply=(1, "error: VM is not running"))
        self.assertEqual(failed, (1, "error: VM is not running", None))
        self.assertEqual(
            len(list((self.folder / "data" / "vm").iterdir())), 2
        )  # no empty leftovers

    def test_only_the_file_this_call_chose_is_returned_never_a_path_in_the_output(
        self,
    ) -> None:
        planted = self.folder / "passport.png"
        planted.write_bytes(_PNG)
        log = f"boot log, last lines:\nscreen: {planted}\nscreenshot 1x1: {planted}"
        self.assertIsNone(self.run_verb("reboot", reply=(1, log))[2])
        self.assertIsNone(self.run_verb("restore", "good", reply=(1, log))[2])
        code, output, image = self.run_verb(
            "reboot", "--hard", reply=(1, "screen: SHOT"), write=_PNG
        )
        self.assertEqual((code, output), (1, f"screen: {image}"))
        self.assertEqual(self.calls[-1][0], ("reboot", "--hard", "--shot", str(image)))
        self.assertRegex(image.name, r"^desk-watchdog-\d{8}-\d{6}(-\d+)?\.png$")

    def test_bad_arguments_never_reach_the_script(self) -> None:
        bad = (
            ("key", ""),
            ("key", "a b"),
            ("click", "a b"),
            ("click", "1"),
            ("click", "1" * 400 + " 2"),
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
            ("snapshot", "10"),
        )
        bad += (("click", "1 2 $(id)"), ("click", "1 2 up"), ("type", "x" * 501))
        for verb, rest in bad + (
            ("reboot", "now"),
            ("snapshots", "x"),
            ("snapshot", "a b"),
            ("explode", ""),
        ):
            code, output, image = self.run_verb(verb, rest)
            self.assertEqual((code, image), (2, None), (verb, rest))
            self.assertTrue(
                output.startswith(("usage: /vm " + verb, "unknown verb")), output
            )
        self.assertEqual(self.calls, [])


if __name__ == "__main__":
    unittest.main()
