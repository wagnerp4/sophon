"""bubblewrap is only taken from system paths that root controls, never from PATH."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from integrations.shell import sandbox
from integrations.shell.runner import ShellSession

UNAVAILABLE = "error: sandbox unavailable"


@unittest.skipIf(sys.platform == "win32", "POSIX ownership and modes")
class BwrapLookupTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name).resolve()
        self.planted = self.dir / "bwrap"
        self.marker = self.dir / "ran"
        self.planted.write_text(f"#!/bin/sh\ntouch '{self.marker}'\n", encoding="utf-8")
        self.planted.chmod(0o755)

    def _trusted(self, *paths: Path) -> str | None:
        names = tuple(str(path) for path in paths)
        with mock.patch.object(sandbox, "_BWRAP_PATHS", names):
            return sandbox.trusted_bwrap()

    def test_planted_on_path_never_runs(self) -> None:
        path = f"{self.dir}{os.pathsep}{os.environ.get('PATH', '')}"
        session = ShellSession(cwd=self.dir)
        session.sandbox_workspace = self.dir
        with (
            mock.patch.dict(os.environ, {"PATH": path}),
            mock.patch.object(sandbox, "_BWRAP_PATHS", ()),
            mock.patch.object(sandbox.landlock_supported, "cached", False, create=True),
        ):
            for mode in ("read-only", "workspace-write"):
                session.sandbox_mode = mode
                self.assertEqual(session.run("true").output, UNAVAILABLE)
        self.assertFalse(self.marker.exists())

    @unittest.skipIf(os.name == "posix" and os.geteuid() == 0, "files belong to root")
    def test_user_owned_file_is_rejected(self) -> None:
        self.assertIsNone(self._trusted(self.planted))

    def test_writable_by_others_is_rejected(self) -> None:
        self.planted.chmod(0o777)
        self.assertIsNone(self._trusted(self.planted))

    def test_system_program_is_accepted_after_bad_entries(self) -> None:
        loop = self.dir / "loop"
        loop.symlink_to(loop)
        good = Path("/bin/ls")
        found = self._trusted(self.dir / "missing", loop, self.dir, good)
        self.assertEqual(found, str(good.resolve()))

    def test_symlink_is_judged_by_its_target(self) -> None:
        self.planted.chmod(0o777)
        link = self.dir / "link"
        link.symlink_to(self.planted)
        self.assertIsNone(self._trusted(link))

    @unittest.skipIf(sys.platform.startswith("linux"), "hosts without bubblewrap")
    def test_other_systems_never_probe(self) -> None:
        with (
            mock.patch.object(sandbox, "_syscall") as syscall,
            mock.patch.object(sandbox, "trusted_bwrap", return_value="/bin/ls"),
        ):
            argv = sandbox.linux_confined_argv(
                "true", workspace=self.dir, cwd=self.dir, mode="read-only"
            )
        self.assertEqual(argv, UNAVAILABLE)
        syscall.assert_not_called()

    def test_wsl_route_names_the_full_path(self) -> None:
        with mock.patch.object(sandbox, "_wsl_bwrap_available", return_value=True):
            argv = sandbox.windows_confined_argv(
                "true", workspace=self.dir, cwd=self.dir, mode="read-only"
            )
        self.assertTrue(argv[-1].startswith("'/usr/bin/bwrap' "))

    def test_wsl_probe_does_not_search_path(self) -> None:
        done = subprocess.CompletedProcess([], 0)
        cached = mock.patch.object(
            sandbox._wsl_bwrap_available, "cached", None, create=True
        )
        with (
            cached,
            mock.patch.object(sandbox.subprocess, "run", return_value=done) as run,
        ):
            self.assertTrue(sandbox._wsl_bwrap_available())
        self.assertEqual(run.call_args.args[0][-3:], ["test", "-x", "/usr/bin/bwrap"])


if __name__ == "__main__":
    unittest.main()
