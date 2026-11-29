from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from integrations.shell import landlock, sandbox
from integrations.shell.runner import ShellResult, ShellSession
from integrations.shell.tools import execute_shell_tool

_CAN_CONFINE = sys.platform.startswith("linux") and (
    bool(sandbox.shutil.which("bwrap")) or landlock.abi_version() >= 4
)


@unittest.skipUnless(_CAN_CONFINE, "needs bubblewrap or Landlock")
class ConfinedToolTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = Path(tempfile.mkdtemp())
        self.workspace = tmp / "ws"
        (self.workspace / "src").mkdir(parents=True)
        (self.workspace / "src" / "a.txt").write_text("hello\n", encoding="utf-8")
        (self.workspace / ".env").write_text("SECRET=1\n", encoding="utf-8")
        self.outside = tmp / "outside"
        (self.outside / "inner").mkdir(parents=True)
        (self.outside / "private.txt").write_text("PRIVATE\n", encoding="utf-8")
        self.session = ShellSession(cwd=self.workspace)
        self.session.sandbox_mode = "read-only"
        self.session.sandbox_workspace = self.workspace
        self.home = (
            Path(tempfile.mkdtemp(dir=Path.home()))
            if os.access(Path.home(), os.W_OK)
            else None
        )

    def tearDown(self) -> None:
        if self.home is not None:
            for child in self.home.iterdir():
                child.unlink()
            self.home.rmdir()

    def _tool(self, name: str, **arguments: object) -> str:
        return execute_shell_tool(self.session, name, arguments)

    def test_workspace_reads_and_listing_work(self) -> None:
        self.assertIn("src/", self._tool("shell_ls").split())
        self.assertEqual(self._tool("shell_ls", path="src"), "a.txt")
        self.assertEqual(self._tool("shell_read", path="src/a.txt"), "hello")
        self.assertTrue(
            self._tool("shell_read", path="src").startswith("error: not a file")
        )

    def test_secrets_stay_hidden_from_read(self) -> None:
        self.assertNotIn("SECRET", self._tool("shell_read", path=".env"))

    @unittest.skipUnless(
        os.access(Path.home(), os.W_OK) and landlock.abi_version() >= 4,
        "needs Landlock and a writable home",
    )
    def test_home_files_the_sandbox_hides_are_hidden_from_the_tools(self) -> None:
        (self.home / "private.txt").write_text("PRIVATE\n", encoding="utf-8")
        read = self._tool("shell_read", path=str(self.home / "private.txt"))
        listing = self._tool("shell_ls", path=str(self.home))
        self.assertNotIn("PRIVATE", read)
        self.assertNotIn(
            "private.txt", listing if not listing.startswith("error") else ""
        )

    def test_cd_follows_the_sandbox(self) -> None:
        self.assertEqual(
            self._tool("shell_cd", path="src"), str((self.workspace / "src").resolve())
        )
        self.assertEqual(
            self._tool("shell_pwd"), str((self.workspace / "src").resolve())
        )
        self.assertTrue(self._tool("shell_cd", path="missing").startswith("error:"))
        result = self.session.run("cd ..", timeout_s=30)
        self.assertTrue(result.handled_as_cd)
        self.assertEqual(self.session.cwd, self.workspace.resolve())

    def test_cd_works_whatever_the_login_shell(self) -> None:
        # The launcher runs $SHELL. dash has no "builtin", so shell_cd failed for every path.
        with patch.dict(os.environ, {"SHELL": "/bin/sh"}):
            self.assertEqual(
                self._tool("shell_cd", path="src"),
                str((self.workspace / "src").resolve()),
            )

    def test_cd_home_under_bubblewrap_alone_leaves_the_session_usable(self) -> None:
        with patch.object(sandbox, "landlock_usable", lambda *_a, **_k: False):
            self.assertTrue(self._tool("shell_cd").startswith("error:"))
            self.assertEqual(
                self._tool("shell_cd", path="src"), str((self.workspace / "src").resolve())
            )

    def test_profile_timeout_caps_every_command(self) -> None:
        import time

        self.session.sandbox_timeout_s = 1
        started = time.perf_counter()
        result = self.session.run("sleep 20", timeout_s=60)
        self.assertEqual(result.exit_code, 124)
        self.assertLess(time.perf_counter() - started, 10)

    def test_full_mode_keeps_host_side_tools(self) -> None:
        self.session.sandbox_mode = "full"
        self.assertEqual(
            self._tool("shell_read", path=str(self.outside / "private.txt")),
            "PRIVATE\n",
        )


if __name__ == "__main__":
    unittest.main()


class RoutingTests(unittest.TestCase):
    """Which path a command takes, on any host: the backends themselves are patched out."""

    def setUp(self) -> None:
        self.workspace = Path(tempfile.mkdtemp()).resolve()
        self.session = ShellSession(cwd=self.workspace)
        self.session.sandbox_workspace = self.workspace
        self.ran: list[str] = []

    def _sandboxed(self, command, *, timeout_s, mode):
        self.ran.append(command)
        return ShellResult(exit_code=1, output="error: sandboxed", cwd=self.session.cwd)

    def test_no_cd_form_reaches_the_host_in_a_confined_mode(self) -> None:
        # CD and Set-Location ran host-side and revealed whether a hidden folder exists.
        self.session.sandbox_mode = "read-only"
        with (
            patch.object(ShellSession, "_run_sandboxed", self._sandboxed),
            patch.object(
                ShellSession,
                "handle_cd_command",
                side_effect=AssertionError("host-side cd"),
            ),
        ):
            for command in (
                "CD /Users",
                "Set-Location /Users/x",
                "cd x; ls",
                "cd x &",
                "chdir /",
            ):
                self.session.run(command)
        self.assertEqual(self.session.cwd, self.workspace)
        self.assertTrue(
            all(c.startswith(("cd -- ", "cd x")) for c in self.ran), self.ran
        )

    def test_cd_never_leaves_the_session_where_nothing_runs(self) -> None:
        # Bubblewrap alone empties home: cd ~ worked, then every command was refused, cd included.
        hidden = self.workspace.parent / "home"
        (self.workspace / "src").mkdir()

        def sandboxed(session, command, *, timeout_s, mode):
            if session.cwd == hidden:
                return ShellResult(1, "error: sandbox unavailable (hidden)", session.cwd)
            return ShellResult(0, "ok", session.cwd)

        self.session.sandbox_mode = "read-only"
        with patch.object(ShellSession, "_run_sandboxed", sandboxed):
            ok = execute_shell_tool(self.session, "shell_cd", {"path": str(hidden)})
            self.assertTrue(ok.startswith("error:"), ok)
            self.assertEqual(self.session.cwd, self.workspace)
            self.session.cwd = hidden  # however it got there, cd still gets out
            self.assertEqual(
                execute_shell_tool(self.session, "shell_cd", {"path": str(self.workspace / "src")}),
                str(self.workspace / "src"),
            )

    def test_an_unknown_mode_runs_nothing_on_the_host(self) -> None:
        self.session.sandbox_mode = "invalid"
        (self.workspace / "a.txt").write_text("hello\n", encoding="utf-8")
        for name, args in (
            ("shell_ls", {"path": "."}),
            ("shell_read", {"path": "a.txt"}),
            ("shell_cd", {"path": "/"}),
        ):
            out = execute_shell_tool(self.session, name, args)
            self.assertRegex(out, "sandbox unavailable|sandbox can enter", name)
            self.assertNotIn("hello", out)
        self.assertEqual(self.session.cwd, self.workspace)

    def test_a_vm_home_path_still_expands(self) -> None:
        self.session.sandbox_mode = "vm"
        sent: list[str] = []

        def vm_exec(command, *, cwd, timeout_s, net="", name=""):
            sent.append(command)
            return 0, "/home/sophon\n"

        with patch("integrations.shell.vm.vm_exec", vm_exec):
            execute_shell_tool(self.session, "shell_cd", {})
            execute_shell_tool(self.session, "shell_ls", {"path": "~/my dir"})
        self.assertTrue(sent[0].startswith("cd ~ "), sent)
        self.assertIn("~/'my dir'", sent[1])
