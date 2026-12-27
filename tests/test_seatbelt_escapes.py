"""Confined commands on macOS against the real Seatbelt: what they reach and what they do not.

Each check runs a command through run_confined, as shell_exec does. Listeners for TCP, UDP and a
unix socket run in this process, so a blocked connection is the sandbox and not a missing network.
"""

from __future__ import annotations

import os
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from integrations.shell import sandbox, seatbelt


def _seatbelt_works() -> bool:
    if sys.platform != "darwin" or not os.access(seatbelt.SANDBOX_EXEC, os.X_OK):
        return False
    probe = [seatbelt.SANDBOX_EXEC, "-p", "(version 1)(allow default)", "/usr/bin/true"]
    return subprocess.run(probe, capture_output=True, check=False).returncode == 0


def _temp_dir(case: unittest.TestCase, **options: str) -> Path:
    """A fresh folder, by its real path, removed when the test ends."""
    path = Path(os.path.realpath(tempfile.mkdtemp(**options)))
    case.addCleanup(shutil.rmtree, path, ignore_errors=True)
    return path


@unittest.skipUnless(_seatbelt_works(), "needs macOS with a usable sandbox-exec")
class SeatbeltEscapeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.ws = _temp_dir(self, prefix="sbx-ws-")
        self.out = _temp_dir(self, prefix="sbx-out-")
        (self.out / "secret").write_text("outside")
        (self.ws / "a.txt").write_text("inside")
        (self.ws / ".env").write_text("TOKEN=1")
        (self.ws / ".git").mkdir()
        (self.ws / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
        (self.ws / "link").symlink_to(self.out / "secret")

    def run_in(self, command: str, mode: str = "workspace-write") -> tuple[int, str]:
        return sandbox.run_confined(
            command, workspace=self.ws, cwd=self.ws, mode=mode, timeout_s=20
        )

    def denied(self, command: str, mode: str = "workspace-write") -> None:
        _code, output = self.run_in(f"{command} && echo ESCAPED", mode)
        self.assertNotIn("ESCAPED", output, command)

    def test_the_workspace_works(self) -> None:
        self.assertEqual(self.run_in("cat a.txt"), (0, "inside"))
        self.assertEqual(self.run_in("echo b > b.txt && cat b.txt"), (0, "b"))
        self.assertEqual(self.run_in("cat a.txt", "read-only"), (0, "inside"))
        self.denied("echo b > c.txt", "read-only")
        self.assertEqual(self.run_in("echo t > $TMPDIR/t && cat $TMPDIR/t")[1], "t")

    def test_files_outside_and_through_links_stay_out_of_reach(self) -> None:
        secret = shlex.quote(str(self.out / "secret"))
        sub = shlex.quote(str(self.out / "sub"))
        for command in (
            f"cat {secret}",
            "cat link",
            f"ls {shlex.quote(str(self.out))}",
            "ls ~",
            f"echo x > {shlex.quote(str(self.out / 'new'))}",
            f": $(echo x > {sub}); test -e {sub}",
            f"ln {secret} hard && cat hard",
        ):
            self.denied(command)
        self.assertEqual(sorted(p.name for p in self.out.iterdir()), ["secret"])

    def test_env_files_and_git_are_protected(self) -> None:
        for command in (
            "cat .env",
            "cp .env x",
            "mv .env x",
            "rm .env",
            "echo y > .env",
            "echo y > .git/HEAD",
            "mv .git g",
            "touch .git/hooks",
            "mkdir sophon",
            "echo x > sophon.py",
        ):
            self.denied(command)
        self.assertEqual((self.ws / ".env").read_text(), "TOKEN=1")
        self.assertTrue((self.ws / ".git" / "HEAD").read_text().startswith("ref:"))

    def test_code_below_the_workspace_root_cannot_be_moved_aside(self) -> None:
        src = self.ws / "p" / "s" / "src"
        src.mkdir(parents=True)
        (src / "mod.py").write_text("ok")
        own = (*sandbox._OWN_CODE, str(src))
        with mock.patch.object(sandbox, "_OWN_CODE", own):
            for command in (
                "echo bad > p/s/src/mod.py",
                "mv p q",
                "mv p/s p/t",
                "rm -rf p",
            ):
                self.denied(command)
            self.assertEqual(self.run_in("touch p/new && echo ok")[1], "ok")
        self.assertEqual((src / "mod.py").read_text(), "ok")

    def test_sophon_s_own_policy_below_the_workspace_root_is_read_only(self) -> None:
        policy = self.ws / "code" / "sophon" / ".sophon"
        policy.mkdir(parents=True)
        (policy / "harness.yaml").write_text("mode: plan")
        with mock.patch.object(sandbox, "_OWN_POLICY", (str(policy),)):
            for command in (
                "echo 'mode: agent' > code/sophon/.sophon/harness.yaml",
                "echo 'cap: 0' > code/sophon/.sophon/energy.local.yaml",
                "rm code/sophon/.sophon/harness.yaml",
                "mv code/sophon code/other",
                "(sleep 0.1; echo x > code/sophon/.sophon/late.yaml) & wait; test -e code/sophon/.sophon/late.yaml",
            ):
                self.denied(command)
            self.assertEqual(self.run_in("touch code/sophon/new && echo ok")[1], "ok")
        self.assertEqual((policy / "harness.yaml").read_text(), "mode: plan")

    def test_a_linked_venv_cannot_be_pointed_elsewhere(self) -> None:
        (self.ws / "venv-real").mkdir()
        (self.ws / ".venv").symlink_to(self.ws / "venv-real")
        with mock.patch.object(sandbox, "_OWN_LINKS", (str(self.ws / ".venv"),)):
            self.denied("rm .venv")
            self.denied("ln -sfn a.txt .venv")
            self.denied("mv .venv v2")
        self.assertEqual(os.readlink(self.ws / ".venv"), str(self.ws / "venv-real"))

    def test_sophon_bytecode_cannot_appear_at_the_root(self) -> None:
        self.denied("echo x > sophon.pyc")
        self.denied("echo x > SOPHON.PYC")

    def test_env_files_stay_hidden_in_extra_read_folders(self) -> None:
        (self.out / ".env").write_text("TOKEN=2")
        (self.out / ".env.example").write_text("TOKEN=")
        with mock.patch.dict(os.environ, {"SOPHON_SANDBOX_READ": str(self.out)}):
            self.assertEqual(
                self.run_in(f"cat {shlex.quote(str(self.out / 'secret'))}")[1],
                "outside",
            )
            self.denied(f"cat {shlex.quote(str(self.out / '.env'))}")
            self.denied(f"cat {shlex.quote(str(self.out / '.env.example'))}")
        for data in seatbelt.DATA_UNDER_ROOTS:
            if os.path.isdir(data):
                self.denied(f"ls {data}")

    def test_no_network_of_any_kind(self) -> None:
        tcp = socket.create_server(("127.0.0.1", 0))
        udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        udp.bind(("127.0.0.1", 0))
        udp.settimeout(0.5)
        path = os.path.join(_temp_dir(self, prefix="sbx-", dir="/tmp"), "s")
        unix = socket.socket(socket.AF_UNIX)
        unix.bind(path)
        unix.listen(1)
        for sock in (tcp, udp, unix):
            self.addCleanup(sock.close)
        py = "python3 -c " + shlex.quote(
            "import socket, sys; k, a = sys.argv[1], sys.argv[2]\n"
            "if k == 'tcp': socket.create_connection(('127.0.0.1', int(a)), 2)\n"
            "if k == 'udp': socket.socket(2, 2).sendto(b'x', ('127.0.0.1', int(a)))\n"
            "if k == 'unix': socket.socket(1).connect(a)\n"
        )
        self.denied(f"{py} tcp {tcp.getsockname()[1]}")
        self.denied(f"{py} udp {udp.getsockname()[1]}")
        self.denied(f"{py} unix {shlex.quote(path)}")
        with self.assertRaises(TimeoutError):
            udp.recvfrom(1)

    def test_no_apple_events_clipboard_or_signals_outside(self) -> None:
        events = "osascript -e 'tell application \"System Events\" to get name of every process'"
        self.denied(events)
        self.assertEqual(self.run_in("pbpaste | wc -c")[1].strip(), "0")
        self.denied(f"kill -0 {os.getpid()}")

    def test_a_timeout_takes_the_commands_children_down(self) -> None:
        pidfile = self.ws / "child.pid"
        start = time.monotonic()
        code, _ = sandbox.run_confined(
            "sleep 60 & echo $! > child.pid; wait",
            workspace=self.ws,
            cwd=self.ws,
            mode="workspace-write",
            timeout_s=1,
        )
        self.assertEqual(code, 124)
        self.assertLess(time.monotonic() - start, 10)
        child = int(pidfile.read_text())
        time.sleep(0.2)
        with self.assertRaises(ProcessLookupError):
            os.kill(child, 0)


if __name__ == "__main__":
    unittest.main()
