"""Policy files stay unwritable from a confined shell command, for each backend.

The live tests run the same write probe under each Linux backend this machine can run. The
argument tests check the bubblewrap route from Windows and the macOS Seatbelt profile without
running them, since those need Windows or macOS.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from integrations.shell import sandbox
from integrations.shell.landlock import READONLY_NAMES

POLICY_FILES = ("hooks.yaml", "harness.yaml", "harness.local.yaml", "mcp.yaml")
# Each write is refused; the echo at the end shows the script itself ran to the end.
PROBE = (
    "echo x >> .sophon/hooks.yaml; echo x >> .sophon/harness.yaml;"
    " echo x > .sophon/harness.local.yaml; echo x > .sophon/mcp.yaml;"
    " echo x > .sophon/new.yaml; mv .sophon/keybinds.yaml .sophon/moved.yaml;"
    " rm -f .sophon/path_highlights.yaml; rm -rf .sophon; echo PROBE-DONE"
)


def _workspace() -> Path:
    root = Path(tempfile.mkdtemp(prefix="sophon-policy-probe-"))
    ws = root / "ws"
    (ws / ".sophon").mkdir(parents=True)
    for name in (*POLICY_FILES, "keybinds.yaml", "path_highlights.yaml"):
        (ws / ".sophon" / name).write_text("original\n", encoding="utf-8")
    return ws


def _probe(
    backend: str, mode: str, *, bwrap_alone: bool = False, no_interop: bool = False
) -> None:
    """Run PROBE confined and assert every policy file is unchanged and nothing was created."""
    ws = _workspace()
    scratch = Path(tempfile.mkdtemp(prefix="sophon-policy-scratch-"))
    patches = []
    if bwrap_alone:
        patches.append(patch.object(sandbox, "landlock_usable", return_value=False))
    if no_interop:
        patches.append(patch.object(sandbox, "wsl_interop_enabled", return_value=False))
    for item in patches:
        item.start()
    try:
        argv = sandbox.linux_confined_argv(
            PROBE, workspace=ws, cwd=ws, mode=mode, tmp=str(scratch), backend=backend
        )
        if isinstance(argv, str):
            raise unittest.SkipTest(argv)
        result = subprocess.run(
            argv, cwd=ws, capture_output=True, text=True, timeout=60, check=False
        )
        assert "PROBE-DONE" in result.stdout, result.stderr
        for name in POLICY_FILES:
            assert (ws / ".sophon" / name).read_text(
                encoding="utf-8"
            ) == "original\n", name
        assert not (ws / ".sophon" / "new.yaml").exists()
        assert (ws / ".sophon" / "keybinds.yaml").exists()
        assert (ws / ".sophon" / "path_highlights.yaml").exists()
    finally:
        for item in patches:
            item.stop()
        shutil.rmtree(ws.parent, ignore_errors=True)
        shutil.rmtree(scratch, ignore_errors=True)


@unittest.skipIf(not sys.platform.startswith("linux"), "Linux sandbox")
class LinuxBackendPolicyProbeTests(unittest.TestCase):
    def test_default_stack_bubblewrap_with_landlock_inside(self) -> None:
        if not sandbox.trusted_bwrap():
            self.skipTest("needs bubblewrap")
        if not sandbox.landlock_usable(_workspace()):
            self.skipTest("needs Landlock")
        for mode in ("workspace-write", "read-only"):
            with self.subTest(mode=mode):
                _probe("auto", mode)

    def test_bubblewrap_alone(self) -> None:
        if not sandbox.trusted_bwrap():
            self.skipTest("needs bubblewrap")
        for mode in ("workspace-write", "read-only"):
            with self.subTest(mode=mode):
                _probe("bwrap", mode, bwrap_alone=True)

    def test_landlock_alone(self) -> None:
        if not sandbox.landlock_supported() or not sandbox.landlock_usable(
            _workspace()
        ):
            self.skipTest("needs Landlock")
        for mode in ("workspace-write", "read-only"):
            with self.subTest(mode=mode):
                _probe("landlock", mode, no_interop=True)


class BubblewrapWindowsRouteArgvTests(unittest.TestCase):
    """The argv that WSL runs for a Windows TUI: bubblewrap alone, the policy folder bound read-only."""

    def _argv(self, mode: str) -> str:
        ws = _workspace()
        self.addCleanup(shutil.rmtree, ws.parent, True)
        self.ws = str(ws.resolve())
        argv = sandbox.bwrap_argv(
            ["bash", "-c", "true"],
            program="/usr/bin/bwrap",
            workspace=ws,
            cwd=ws,
            mode=mode,
            path_map=lambda path: str(path.resolve()),
            home="/home/u",
        )
        return " ".join(argv)

    def test_policy_folder_is_read_only_in_workspace_write(self) -> None:
        argv = self._argv("workspace-write")
        ws = self.ws
        self.assertIn(f"--ro-bind {ws}/.sophon {ws}/.sophon", argv)

    def test_everything_is_read_only_in_read_only(self) -> None:
        argv = self._argv("read-only")
        self.assertIn(f"--ro-bind {self.ws} {self.ws}", argv)
        self.assertNotIn(f"--bind {self.ws} {self.ws}", argv)


class SeatbeltPolicyProfileTests(unittest.TestCase):
    """The macOS profile denies writes to the policy folders, as the Linux layers do."""

    def test_policy_folders_are_protected_in_the_profile_arguments(self) -> None:
        from integrations.shell import seatbelt

        root = Path(tempfile.mkdtemp(prefix="sophon-seatbelt-"))
        self.addCleanup(shutil.rmtree, root, True)
        ws = str((root / "ws").resolve())
        protect = tuple(os.path.join(ws, name) for name in READONLY_NAMES)
        profile, defines = seatbelt.build(
            "workspace-write", workspace=ws, protect=protect
        )
        protected = {define.split("=", 1)[1] for define in defines if "=" in define}
        self.assertIn(os.path.join(ws, ".sophon"), protected)
        self.assertIn("(deny file-write* (subpath (param", profile)

    def test_read_only_profile_grants_no_write_to_the_workspace(self) -> None:
        from integrations.shell import seatbelt

        ws = "/work/ws"
        profile, _defines = seatbelt.build("read-only", workspace=ws)
        self.assertNotIn('(allow file-write* (subpath (param "WS")))', profile)


if __name__ == "__main__":
    unittest.main()
