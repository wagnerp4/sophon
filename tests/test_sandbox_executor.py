from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from integrations.shell import landlock, sandbox
from integrations.shell.runner import ShellSession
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
