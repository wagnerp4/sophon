from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from integrations.shell import landlock
from integrations.shell.runner import ShellSession

_LAUNCHER = _SRC / "integrations" / "shell" / "landlock.py"
_HAS_LANDLOCK = landlock.abi_version() >= 1


def _launch(mode: str, workspace: Path, script: str) -> subprocess.CompletedProcess:
    argv = [
        sys.executable,
        "-I",
        "-S",
        str(_LAUNCHER),
        "--mode",
        mode,
        "--workspace",
        str(workspace),
    ]
    return subprocess.run(
        [*argv, "--", "/bin/sh", "-c", script],
        cwd=workspace,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


def _in_child(body) -> int:
    """Run body in a forked child, because a Landlock ruleset cannot be lifted again."""
    pid = os.fork()
    if pid == 0:
        try:
            os._exit(int(body()))
        except BaseException:  # noqa: BLE001 - a forked child must exit here, never unwind into the test runner
            os._exit(70)
    return os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1])


def _can_write(path: Path) -> bool:
    try:
        path.write_text("x", encoding="utf-8")
    except OSError:
        return False
    return True


class HandledRightsTests(unittest.TestCase):
    def test_handled_set_grows_with_the_abi(self) -> None:
        self.assertFalse(landlock.handled_fs(1) & (landlock.REFER | landlock.TRUNCATE))
        self.assertTrue(landlock.handled_fs(2) & landlock.REFER)
        self.assertTrue(landlock.handled_fs(3) & landlock.TRUNCATE)
        self.assertTrue(landlock.handled_fs(1) & landlock.WRITE_FILE)


@unittest.skipUnless(_HAS_LANDLOCK, "needs a kernel with Landlock")
class RestrictTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = Path(tempfile.mkdtemp())
        self.inside = tmp / "inside"
        self.outside = tmp / "outside"
        self.inside.mkdir()
        self.outside.mkdir()
        self.victim = self.outside / "victim.txt"
        self.victim.write_text("original\n", encoding="utf-8")

    def test_read_rule_alone_denies_every_write(self) -> None:
        def body() -> int:
            landlock.restrict([("/", landlock.READ)])
            readable = self.victim.read_text(encoding="utf-8") == "original\n"
            return 0 if readable and not _can_write(self.inside / "a.txt") else 1

        self.assertEqual(_in_child(body), 0)

    def test_write_rule_stops_at_its_directory(self) -> None:
        def body() -> int:
            landlock.restrict(
                [
                    ("/", landlock.READ),
                    (str(self.inside), landlock.READ | landlock.WRITE),
                ]
            )
            escaped = _can_write(self.outside / "b.txt")
            try:
                os.truncate(self.victim, 0)
                escaped = True
            except OSError:
                pass
            return 0 if _can_write(self.inside / "a.txt") and not escaped else 1

        self.assertEqual(_in_child(body), 0)
        self.assertEqual(self.victim.read_text(encoding="utf-8"), "original\n")

    def test_file_rule_grants_only_that_file(self) -> None:
        def body() -> int:
            landlock.restrict(
                [
                    ("/", landlock.READ),
                    (str(self.victim), landlock.READ | landlock.WRITE),
                ]
            )
            return (
                0
                if _can_write(self.victim)
                and not _can_write(self.outside / "other.txt")
                else 1
            )

        self.assertEqual(_in_child(body), 0)


@unittest.skipUnless(_HAS_LANDLOCK, "needs a kernel with Landlock")
class LauncherTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = Path(tempfile.mkdtemp())
        self.workspace = tmp / "ws"
        self.outside = tmp / "outside"
        self.workspace.mkdir()
        self.outside.mkdir()
        self.victim = self.outside / "victim.txt"
        self.victim.write_text("original\n", encoding="utf-8")

    def test_read_only_blocks_every_write(self) -> None:
        result = _launch(
            "read-only",
            self.workspace,
            f"echo x > in.txt; echo x > {self.outside}/new.txt; echo ran",
        )
        self.assertIn("ran", result.stdout)
        self.assertFalse((self.workspace / "in.txt").exists())
        self.assertFalse((self.outside / "new.txt").exists())

    def test_workspace_write_stops_at_the_workspace(self) -> None:
        script = f"echo x > in.txt; echo x > {self.outside}/new.txt; truncate -s 0 {self.victim}; : > {self.victim}"
        _launch("workspace-write", self.workspace, script)
        self.assertTrue((self.workspace / "in.txt").exists())
        self.assertFalse((self.outside / "new.txt").exists())
        self.assertEqual(self.victim.read_text(encoding="utf-8"), "original\n")

    def test_reads_and_dev_null_keep_working(self) -> None:
        result = _launch(
            "read-only",
            self.workspace,
            f"cat {self.victim} 2>/dev/null && echo x > /dev/null && echo ok",
        )
        self.assertEqual(result.stdout.split(), ["original", "ok"])

    def test_bad_arguments_refuse_without_running(self) -> None:
        result = _launch("full", self.workspace, f"touch {self.outside}/ran")
        self.assertEqual(result.returncode, landlock.EXIT_REFUSED)
        self.assertIn("sandbox unavailable", result.stderr)
        self.assertFalse((self.outside / "ran").exists())

    def test_abi_flag_reports_the_probe(self) -> None:
        out = subprocess.run(
            [sys.executable, "-I", "-S", str(_LAUNCHER), "--abi"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(int(out.stdout), landlock.abi_version())


@unittest.skipUnless(_HAS_LANDLOCK, "needs a kernel with Landlock")
class RunnerTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = Path(tempfile.mkdtemp())
        self.workspace = tmp / "ws"
        self.outside = tmp / "outside"
        self.workspace.mkdir()
        self.outside.mkdir()

    def _run(self, mode: str, command: str):
        session = ShellSession(cwd=self.workspace)
        session.sandbox_mode = mode
        session.sandbox_workspace = self.workspace
        return session.run(command, timeout_s=30)

    def test_read_only_session_runs_but_cannot_write(self) -> None:
        result = self._run("read-only", "echo x > in.txt; echo ran")
        self.assertIn("ran", result.output)
        self.assertFalse((self.workspace / "in.txt").exists())

    def test_workspace_write_session_writes_inside_only(self) -> None:
        result = self._run(
            "workspace-write", f"echo x > in.txt && echo x > {self.outside}/out.txt"
        )
        self.assertNotEqual(result.exit_code, 0)
        self.assertTrue((self.workspace / "in.txt").exists())
        self.assertFalse((self.outside / "out.txt").exists())


if __name__ == "__main__":
    unittest.main()
