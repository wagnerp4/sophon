"""How a deploy from WSL starts PowerShell on Windows."""

from __future__ import annotations

import base64
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from cli.host import windows_deploy


class StorePwshTests(unittest.TestCase):
    def run_pwsh(self, command: str, cwd: str, code: int = 0) -> tuple[int, list[str]]:
        done = subprocess.CompletedProcess([], code, stdout="", stderr="")
        with (
            mock.patch.object(
                windows_deploy.shutil, "which", return_value="/c/cmd.exe"
            ),
            mock.patch.object(
                windows_deploy.subprocess, "run", return_value=done
            ) as run,
        ):
            result = windows_deploy.run_store_pwsh(command, windows_cwd=cwd)
        return result, run.call_args.args[0]

    def script(self, argv: list[str]) -> str:
        encoded = argv[argv.index("-EncodedCommand") + 1]
        return base64.b64decode(encoded).decode("utf-16-le")

    def test_no_argument_needs_quoting_on_the_way_to_windows(self) -> None:
        _, argv = self.run_pwsh("& 'C:\\my tools\\uv.exe' sync", "C:\\a b\\sophon")
        for argument in argv:
            self.assertNotRegex(argument, r"[\s\"'$&;|<>^%]")

    def test_the_script_runs_the_command_in_the_deploy_root(self) -> None:
        _, argv = self.run_pwsh("& 'uv.exe' sync", "C:\\it's here")
        script = self.script(argv)
        self.assertTrue(script.startswith("$ErrorActionPreference = 'Stop'; "))
        self.assertIn(
            "Set-Location -LiteralPath 'C:\\it''s here'; & 'uv.exe' sync; ", script
        )
        self.assertTrue(script.endswith("{ exit $LASTEXITCODE }"))

    def test_the_exit_code_of_the_command_is_returned(self) -> None:
        self.assertEqual(self.run_pwsh("x", "C:\\", code=2)[0], 2)

    def test_the_sync_keeps_the_window_support_of_the_app(self) -> None:
        with (
            mock.patch.object(windows_deploy, "_windows_uv_command", return_value="uv"),
            mock.patch.object(
                windows_deploy, "windows_runtime_root", return_value="C:\\s"
            ),
            mock.patch.object(windows_deploy, "run_store_pwsh", return_value=0) as run,
        ):
            windows_deploy.sync_windows_venv()
        self.assertIn(
            "sync --extra tui --extra finetune --extra app", run.call_args.args[0]
        )


@unittest.skipUnless(shutil.which("rsync"), "rsync is not installed")
class SourceCopyTests(unittest.TestCase):
    def test_a_deploy_keeps_what_the_windows_app_saved(self) -> None:
        kept = (
            "data/chats/ses_0123456789ab/records.jsonl",
            "data/chat_logs/log.txt",
            "data/chat_audio/reply.wav",
            "data/memory/chat.sqlite",
            ".env",
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            source, dest = Path(temp_dir) / "wsl", Path(temp_dir) / "windows"
            (source / "src").mkdir(parents=True)
            (source / "src/new.py").write_text("", encoding="utf-8")
            for name in (*kept, "src/removed.py"):
                (dest / name).parent.mkdir(parents=True, exist_ok=True)
                (dest / name).write_text("windows", encoding="utf-8")
            windows_deploy.rsync_source_to_windows(source, dest)
            for name in kept:
                self.assertTrue((dest / name).is_file(), name)
            self.assertTrue((dest / "src/new.py").is_file())
            self.assertFalse((dest / "src/removed.py").exists())


if __name__ == "__main__":
    unittest.main()
