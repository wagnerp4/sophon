"""bubblewrap is only taken from system paths that root controls, never from PATH."""

from __future__ import annotations

import base64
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

from integrations.shell import landlock, sandbox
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
            mock.patch.object(sys, "platform", "linux"),  # the Linux lookup; macOS uses Seatbelt
        ):
            for mode in ("read-only", "workspace-write"):
                session.sandbox_mode = mode
                output = session.run("true").output
                self.assertTrue(output.startswith(UNAVAILABLE), output)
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

    def _as_root(self, *paths: Path, strangers: tuple[Path, ...] = ()) -> str | None:
        """The answer if root owned everything except strangers."""
        real_lstat = os.lstat

        def lstat(path: object, **kwargs: object) -> os.stat_result:
            fields = list(real_lstat(path, **kwargs))
            fields[4] = 1000 if Path(str(path)) in strangers else 0
            return os.stat_result(fields)

        with mock.patch.object(sandbox.os, "lstat", lstat):
            return self._trusted(*paths)

    def test_every_step_must_belong_to_root(self) -> None:
        sub = self.dir / "sub"
        sub.mkdir()
        sub.chmod(0o755)  # whatever the umask is
        program = self.planted.rename(sub / "bwrap")
        link = self.dir / "link"
        link.symlink_to("sub/../sub/bwrap")
        for name in (program, link):
            self.assertEqual(self._as_root(name), str(program))
        for stranger in (self.dir, sub, program, link):
            self.assertIsNone(self._as_root(link, strangers=(stranger,)))

    def test_no_step_may_be_writable_by_others(self) -> None:
        sub = self.dir / "sub"
        sub.mkdir()
        sub.chmod(0o755)  # whatever the umask is
        program = self.planted.rename(sub / "bwrap")
        link = self.dir / "link"
        link.symlink_to(program)
        for path in (sub, program):
            for mode in (0o775, 0o757):
                path.chmod(mode)
                self.assertIsNone(self._as_root(link), (path, oct(mode)))
            path.chmod(0o755)
        sub.chmod(0o1775)
        self.assertEqual(self._as_root(link), str(program))
        program.chmod(0o1775)
        self.assertIsNone(self._as_root(link))

    def test_symlink_loop_ends(self) -> None:
        loop = self.dir / "loop"
        loop.symlink_to(loop)
        self.assertIsNone(self._as_root(loop))

    def test_must_be_an_executable_file(self) -> None:
        self.assertIsNone(self._as_root(self.dir))
        self.planted.chmod(0o644)
        self.assertIsNone(self._as_root(self.planted))

    def test_link_in_a_writable_directory_is_rejected(self) -> None:
        bin_dir = self.dir / "bin"
        bin_dir.mkdir()
        bin_dir.chmod(0o2775)
        (bin_dir / "bwrap").symlink_to("/bin/ls")
        self.assertIsNone(self._as_root(bin_dir / "bwrap"))
        self.assertNotIn("/usr/local/bin/bwrap", sandbox._BWRAP_PATHS)

    def test_linux_route_runs_the_trusted_program(self) -> None:
        with (
            mock.patch.object(sandbox.sys, "platform", "linux"),
            mock.patch.object(sandbox, "landlock_supported", return_value=False),
            mock.patch.object(sandbox, "trusted_bwrap", return_value="/x/bwrap"),
        ):
            argv = sandbox.linux_confined_argv(
                "true", workspace=self.dir, cwd=self.dir, mode="read-only"
            )
        self.assertEqual(argv[0], "/x/bwrap")

    @unittest.skipIf(sys.platform.startswith("linux"), "hosts without bubblewrap")
    def test_other_systems_never_probe(self) -> None:
        with (
            mock.patch.object(landlock, "_syscall") as syscall,
            mock.patch.object(sandbox, "trusted_bwrap", return_value="/bin/ls"),
        ):
            argv = sandbox.linux_confined_argv(
                "true", workspace=self.dir, cwd=self.dir, mode="read-only"
            )
        self.assertTrue(argv.startswith(UNAVAILABLE), argv)
        syscall.assert_not_called()

    def test_wsl_route_names_the_full_path(self) -> None:
        with (
            mock.patch.object(sandbox, "_wsl_bwrap_available", return_value=True),
            mock.patch.object(sandbox, "wsl_login", return_value=("/home/u", "")),
        ):
            argv = sandbox.windows_confined_argv(
                "true", workspace=self.dir, cwd=self.dir, mode="read-only"
            )
        script = base64.b64decode(argv[-1].split()[2]).decode("utf-8")
        self.assertTrue(script.startswith("'/usr/bin/bwrap' "), script)

    def test_wsl_probe_does_not_search_path(self) -> None:
        for code in (0, 1):
            done = subprocess.CompletedProcess([], code)
            with (
                mock.patch.object(
                    sandbox._wsl_bwrap_available, "cached", None, create=True
                ),
                mock.patch.object(sandbox.subprocess, "run", return_value=done) as run,
            ):
                self.assertEqual(sandbox._wsl_bwrap_available(), code == 0)
            self.assertEqual(
                run.call_args.args[0][-3:], ["test", "-x", "/usr/bin/bwrap"]
            )


if __name__ == "__main__":
    unittest.main()
