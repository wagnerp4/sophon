"""macOS window spawning: the command reaches Terminal intact. No window is opened."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from cli.host import spawn

_HOSTILE = ["it's", 'say "hi"', "$(echo no)", "`echo no`", "back\\slash", "a;b&&c", "ü"]
_DUMP = (
    "import json,os,sys;"
    "print(json.dumps([sys.argv[1:],os.getcwd(),os.environ['SOPHON_TUI_LOG']]))"
)


class MacosSpawnTests(unittest.TestCase):
    @unittest.skipIf(sys.platform == "win32", "needs a POSIX shell")
    def test_shell_line_survives_hostile_values(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cwd = Path(tmp).resolve() / 'it\'s "a" $HOME dir'
            cwd.mkdir()
            log = str(cwd / "log $(x).txt")
            line = spawn._macos_shell_line(
                [sys.executable, "-c", _DUMP, *_HOSTILE],
                {"SOPHON_TUI_LOG": log, "SECRET_KEY": "x"},
                str(cwd),
            )
            result = subprocess.run(
                ["/bin/sh", "-c", line],
                capture_output=True,
                encoding="utf-8",
                timeout=20,
                check=True,
            )
        self.assertEqual(json.loads(result.stdout), [_HOSTILE, str(cwd), log])
        self.assertNotIn("SECRET_KEY", line)

    def test_shell_line_is_an_argument_not_script_source(self) -> None:
        with mock.patch.object(spawn.subprocess, "Popen") as popen:
            spawn._spawn_macos(_HOSTILE, {}, "/tmp")
        argv = popen.call_args.args[0]
        self.assertEqual(argv[-1], spawn._macos_shell_line(_HOSTILE, {}, "/tmp"))
        self.assertEqual(argv[1:-1:2], ["-e"] * len(spawn._MACOS_SCRIPT))
        self.assertEqual(tuple(argv[2:-1:2]), spawn._MACOS_SCRIPT)

    @unittest.skipUnless(sys.platform == "darwin", "needs osacompile")
    def test_script_compiles(self) -> None:
        script = [arg for line in spawn._MACOS_SCRIPT for arg in ("-e", line)]
        with tempfile.TemporaryDirectory() as tmp:
            result = subprocess.run(
                ["osacompile", "-o", str(Path(tmp) / "spawn.scpt"), *script],
                capture_output=True,
                encoding="utf-8",
                timeout=30,
                check=False,
            )
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
