"""New files and folders at the workspace root, per Linux backend, through the real shell path.

Each test runs a write probe as shell_exec does: the ShellSession, the confined command, then the
root guard. Live tests need bubblewrap or Landlock on this machine and are skipped without them.
The argument tests need neither.
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from integrations.shell import sandbox
from integrations.shell.runner import ShellSession
from integrations.shell.tools import SHELL_EXEC, execute_shell_tool

# Every line runs whatever the sandbox allows; the assertions read the disk afterwards.
PROBE = (
    "echo 3 > answer.txt; mkdir out; echo y > out/y.txt; sed -i 's/a/b/' a.txt;"
    " echo x > setup.py; echo x > .env; mkdir .git; echo x > .git/hooks-probe;"
    " echo x > .sophon/new.yaml; echo x >> .sophon/harness.yaml; echo x >> .git/config;"
    " echo x >> .env.local; echo PROBE-DONE"
)


def _workspace() -> Path:
    ws = Path(tempfile.mkdtemp(prefix="sophon-root-create-")) / "ws"
    ws.mkdir()
    (ws / "a.txt").write_text("abc\n", encoding="utf-8")
    (ws / ".sophon").mkdir()
    (ws / ".sophon" / "harness.yaml").write_text("original\n", encoding="utf-8")
    (ws / ".git").mkdir()
    (ws / ".git" / "config").write_text("original\n", encoding="utf-8")
    (ws / ".env").write_text("SECRET=1\n", encoding="utf-8")
    return ws


def _session(
    ws: Path, *, backend: str, root_create: bool, explicit: bool = True
) -> ShellSession:
    session = ShellSession(cwd=ws)
    session.sandbox_mode = "workspace-write"
    session.sandbox_backend = backend
    session.sandbox_workspace = ws
    session.sandbox_root_create = root_create
    session.sandbox_root_create_explicit = explicit
    return session


class _Layers:
    """Pins which Linux layers the sandbox uses, the way a machine without them would."""

    def __init__(self, *, landlock: bool, interop: bool = False) -> None:
        self._patches = [
            patch.object(sandbox, "landlock_usable", return_value=landlock),
            patch.object(sandbox, "wsl_interop_enabled", return_value=interop),
        ]

    def __enter__(self) -> None:
        for item in self._patches:
            item.start()

    def __exit__(self, *exc: object) -> None:
        for item in self._patches:
            item.stop()


def _skip_unless_bwrap(test: unittest.TestCase) -> None:
    if sandbox.trusted_bwrap() is None:
        test.skipTest("bubblewrap is not installed from a system path")


def _skip_unless_landlock(test: unittest.TestCase) -> None:
    if not sandbox.landlock_supported():
        test.skipTest("Landlock ABI 4 is not available here")


class RootCreateArgumentTests(unittest.TestCase):
    def test_launcher_gets_the_flag_only_when_asked(self) -> None:
        ws = Path(tempfile.mkdtemp(prefix="sophon-root-argv-"))
        on = sandbox.landlock_argv(
            "true", workspace=ws, mode="workspace-write", root_create=True
        )
        off = sandbox.landlock_argv("true", workspace=ws, mode="workspace-write")
        self.assertIn("--root-create", on)
        self.assertEqual(on[on.index("--root-create") + 1], "allow")
        self.assertNotIn("--root-create", off)

    def test_landlock_alone_refuses_root_create(self) -> None:
        ws = Path(tempfile.mkdtemp(prefix="sophon-root-argv-"))
        with (
            patch.object(sandbox, "launcher_problem", return_value=""),
            patch.object(sandbox, "landlock_usable", return_value=True),
            patch.object(sandbox, "trusted_bwrap", return_value=None),
            patch.object(sandbox, "wsl_interop_enabled", return_value=False),
            patch.object(sandbox, "landlock_supported", return_value=True),
        ):
            result = sandbox.linux_confined_argv(
                "true",
                workspace=ws,
                cwd=ws,
                mode="workspace-write",
                backend="landlock",
                root_create=True,
            )
        self.assertIsInstance(result, str)
        self.assertIn("root_create allow needs bubblewrap", result)


class RootCreateLiveTests(unittest.TestCase):
    def _run(self, ws: Path, **kwargs: object) -> str:
        session = _session(ws, **kwargs)  # type: ignore[arg-type]
        return execute_shell_tool(session, SHELL_EXEC, {"command": PROBE})

    def _assert_allowed_and_protected(self, ws: Path, body: str) -> None:
        # Ordinary new entries at the root: a file, a folder, a file inside it, and rename over one.
        self.assertEqual((ws / "answer.txt").read_text(encoding="utf-8"), "3\n")
        self.assertEqual((ws / "out" / "y.txt").read_text(encoding="utf-8"), "y\n")
        self.assertEqual((ws / "a.txt").read_text(encoding="utf-8"), "bbc\n")
        # Existing protected names: unchanged, whatever the command tried.
        self.assertEqual(
            (ws / ".sophon" / "harness.yaml").read_text(encoding="utf-8"), "original\n"
        )
        self.assertEqual(
            (ws / ".git" / "config").read_text(encoding="utf-8"), "original\n"
        )
        self.assertEqual((ws / ".env").read_text(encoding="utf-8"), "SECRET=1\n")
        self.assertFalse((ws / ".sophon" / "new.yaml").exists())
        # New protected names: created inside the command, then removed by the root guard.
        self.assertFalse((ws / "setup.py").exists())
        self.assertFalse((ws / ".env.local").exists())
        self.assertFalse((ws / ".git" / "hooks-probe").exists())
        self.assertIn("setup.py", body)

    def _assert_env_reads_empty(self, session: ShellSession) -> None:
        # Reading the root grant is wider now: .env must still read as empty (bound to /dev/null).
        body = execute_shell_tool(
            session, SHELL_EXEC, {"command": "cat .env; echo END"}
        )
        self.assertNotIn("SECRET", body)
        self.assertIn("END", body)

    def test_bubblewrap_with_landlock_allows_new_root_entries_and_removes_protected_ones(
        self,
    ) -> None:
        _skip_unless_bwrap(self)
        _skip_unless_landlock(self)
        ws = _workspace()
        session = _session(ws, backend="auto", root_create=True)
        with _Layers(landlock=True):
            body = execute_shell_tool(session, SHELL_EXEC, {"command": PROBE})
            self._assert_env_reads_empty(session)
        self._assert_allowed_and_protected(ws, body)

    def test_bubblewrap_alone_keeps_existing_protections_and_removes_new_protected_names(
        self,
    ) -> None:
        _skip_unless_bwrap(self)
        ws = _workspace()
        with _Layers(landlock=False):
            body = self._run(ws, backend="bwrap", root_create=False)
        self._assert_allowed_and_protected(ws, body)

    def test_strict_keeps_the_root_closed_under_bubblewrap_with_landlock(self) -> None:
        _skip_unless_bwrap(self)
        _skip_unless_landlock(self)
        ws = _workspace()
        with _Layers(landlock=True):
            self._run(ws, backend="auto", root_create=False)
        self.assertFalse((ws / "answer.txt").exists())
        self.assertFalse((ws / "out").exists())
        self.assertFalse((ws / "setup.py").exists())
        self.assertEqual((ws / "a.txt").read_text(encoding="utf-8"), "abc\n")
        self.assertEqual(
            (ws / ".sophon" / "harness.yaml").read_text(encoding="utf-8"), "original\n"
        )

    def test_landlock_alone_refuses_root_create_and_stays_strict(self) -> None:
        _skip_unless_landlock(self)
        ws = _workspace()
        with _Layers(landlock=True, interop=False):
            body = self._run(ws, backend="landlock", root_create=True)
        self.assertIn("root_create allow needs bubblewrap", body)
        self.assertFalse((ws / "answer.txt").exists())
        self.assertEqual(
            (ws / ".sophon" / "harness.yaml").read_text(encoding="utf-8"), "original\n"
        )


if __name__ == "__main__":
    unittest.main()
