"""`sophon-cli app`: the missing-extra message, the one-window-per-project rule, and a full run."""

from __future__ import annotations

import contextlib
import io
import os
import sys
import tempfile
import unittest
import urllib.request
from pathlib import Path
from unittest import mock

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from click.testing import CliRunner
from test_native_shell import FakeWebview

from cli.native import command as native_command
from cli.native.lock import project_lock
from cli.native.shell import MISSING_SHELL_MESSAGE, ShellMissing
from cli.native.state import lock_path_for


class RunAppTests(unittest.TestCase):
    def setUp(self) -> None:
        self._state = tempfile.TemporaryDirectory()
        self._project = tempfile.TemporaryDirectory()
        self.state_dir = Path(self._state.name) / "native"
        self.project = Path(self._project.name).resolve()
        self._cwd = os.getcwd()
        os.chdir(self.project)
        self.addCleanup(os.chdir, self._cwd)
        self.addCleanup(self._state.cleanup)
        self.addCleanup(self._project.cleanup)
        patcher = mock.patch(
            "cli.native.state.native_state_dir", return_value=self.state_dir
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def _run(self) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = native_command.run_app(
                approval_timeout_s=5.0, debug=False, chat_argv=[]
            )
        return code, out.getvalue(), err.getvalue()

    def test_a_missing_extra_prints_the_install_command_and_starts_nothing(
        self,
    ) -> None:
        with (
            mock.patch(
                "cli.native.shell.load_webview",
                side_effect=ShellMissing(MISSING_SHELL_MESSAGE),
            ),
            mock.patch("cli.native.server.start_server") as start,
        ):
            code, _out, err = self._run()
        self.assertEqual(code, 1)
        self.assertIn("uv sync --extra app", err)
        start.assert_not_called()

    def test_a_second_window_for_the_same_project_is_refused_cleanly(self) -> None:
        fake = FakeWebview()
        with (
            mock.patch("cli.native.shell.load_webview", return_value=fake),
            project_lock(lock_path_for(self.project, self.state_dir)),
        ):
            code, _out, err = self._run()
        self.assertEqual(code, 1)
        self.assertIn("already open", err)
        self.assertEqual(fake.windows, [])

    @unittest.skipIf(os.name == "nt", "the lock test uses POSIX flock semantics")
    def test_a_full_run_opens_one_window_on_the_app_page_and_stops_the_server(
        self,
    ) -> None:
        fake = FakeWebview()
        with mock.patch("cli.native.shell.load_webview", return_value=fake):
            code, out, err = self._run()
        self.assertEqual(code, 0)
        self.assertEqual(len(fake.windows), 1)
        url = fake.windows[0].kwargs["url"]
        self.assertIn("/?shell=app#token=", url)
        token = url.split("#token=", 1)[1]
        self.assertNotIn(token, out)
        self.assertNotIn(token, err)
        port = int(url.split("127.0.0.1:", 1)[1].split("/", 1)[0])
        with self.assertRaises(OSError):
            urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=2)

    @unittest.skipIf(os.name == "nt", "the lock test uses POSIX flock semantics")
    def test_the_lock_is_released_after_the_window_closes(self) -> None:
        fake = FakeWebview()
        with mock.patch("cli.native.shell.load_webview", return_value=fake):
            self.assertEqual(self._run()[0], 0)
            self.assertEqual(self._run()[0], 0)

    def test_the_log_file_records_the_app_and_is_in_the_state_folder(self) -> None:
        fake = FakeWebview()
        with mock.patch("cli.native.shell.load_webview", return_value=fake):
            self._run()
        self.assertTrue((self.state_dir / "logs" / "app.log").exists())


class AppHelpTests(unittest.TestCase):
    def test_help_says_what_the_command_does_and_names_no_token(self) -> None:
        from cli.native.command import app_command

        result = CliRunner().invoke(app_command, ["--help"])
        self.assertEqual(result.exit_code, 0)
        self.assertIn("Open Sophon in its own window", result.output)
        self.assertIn("--debug", result.output)
        self.assertNotIn("token", result.output.lower())


if __name__ == "__main__":
    unittest.main()
