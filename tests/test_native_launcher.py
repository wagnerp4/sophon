"""The double-click launcher: a remembered project, a folder dialog, a cancel, a locked project, errors."""

from __future__ import annotations

import contextlib
import io
import os
import sys
import tempfile
import unittest
from importlib.util import find_spec
from pathlib import Path
from unittest import mock

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))
_TESTS = Path(__file__).resolve().parent
if str(_TESTS) not in sys.path:
    sys.path.insert(0, str(_TESTS))

from test_native_shell import FakeWebview

from cli.native import command as native_command
from cli.native.lock import project_lock
from cli.native.recent import remember
from cli.native.server import RunningServer
from cli.native.state import lock_path_for


class LauncherTests(unittest.TestCase):
    def setUp(self) -> None:
        self._state = tempfile.TemporaryDirectory()
        self._projects = tempfile.TemporaryDirectory()
        self.state_dir = Path(self._state.name).resolve() / "native"
        self.project = Path(self._projects.name).resolve() / "demo"
        self.project.mkdir()
        self.recent = self.state_dir / "recent.json"
        self._cwd = os.getcwd()
        self.addCleanup(os.chdir, self._cwd)
        self.addCleanup(self._state.cleanup)
        self.addCleanup(self._projects.cleanup)
        patcher = mock.patch(
            "cli.native.state.native_state_dir", return_value=self.state_dir
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        self.webview = FakeWebview()
        loader = mock.patch("cli.native.shell.load_webview", return_value=self.webview)
        loader.start()
        self.addCleanup(loader.stop)

    def _launch(self) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = native_command.run_app(
                approval_timeout_s=5.0, debug=False, chat_argv=[], launcher=True
            )
        return code, out.getvalue(), err.getvalue()

    def test_the_last_project_opens_directly_in_a_visible_window(self) -> None:
        remember(self.recent, self.project)
        code, _out, _err = self._launch()
        self.assertEqual(code, 0)
        self.assertEqual(len(self.webview.windows), 1)
        self.assertFalse(self.webview.windows[0].kwargs["hidden"])
        self.assertEqual(self.webview.windows[0].dialog_calls, [])
        self.assertEqual(os.getcwd(), str(self.project))

    @unittest.skipIf(os.name == "nt", "the lock test uses POSIX flock semantics")
    def test_with_no_project_a_hidden_window_asks_then_shows_the_chosen_folder(
        self,
    ) -> None:
        self.webview.windows.clear()
        original = self.webview.create_window

        def create(title: str, **kwargs: object):  # type: ignore[no-untyped-def]
            window = original(title, **kwargs)
            window.dialog_answer = [str(self.project)]
            return window

        self.webview.create_window = create  # type: ignore[method-assign]
        code, _out, _err = self._launch()
        self.assertEqual(code, 0)
        window = self.webview.windows[0]
        self.assertTrue(window.kwargs["hidden"])
        # The page starts a chat, so it must not load before the project is known.
        self.assertRegex(window.kwargs["url"], r"^http://127\.0\.0\.1:\d+/blank\.html$")
        self.assertEqual(len(window.loads), 1)
        self.assertIn("#token=", window.loads[0])
        self.assertEqual(len(window.dialog_calls), 1)
        self.assertTrue(window.shown)
        self.assertEqual(os.getcwd(), str(self.project))
        self.assertIn(str(self.project), self.recent.read_text(encoding="utf-8"))

    @unittest.skipIf(find_spec("webview") is None, "pywebview is not installed")
    def test_no_address_makes_pywebview_share_a_folder(self) -> None:
        from webview.util import is_local_url

        server = RunningServer(51234, "t", mock.Mock(), mock.Mock(), mock.Mock())
        for url in (server.blank_url, server.start_url):
            self.assertFalse(is_local_url(url), url)
        self.assertTrue(is_local_url("about:blank"), "why the empty page is our own")

    @unittest.skipIf(os.name == "nt", "the lock test uses POSIX flock semantics")
    def test_cancelling_the_dialog_closes_the_app_quietly(self) -> None:
        original = self.webview.create_window

        def create(title: str, **kwargs: object):  # type: ignore[no-untyped-def]
            window = original(title, **kwargs)
            window.dialog_answer = None
            return window

        self.webview.create_window = create  # type: ignore[method-assign]
        code, _out, _err = self._launch()
        self.assertEqual(code, 0)
        self.assertTrue(self.webview.windows[0].destroyed)
        self.assertFalse(self.webview.windows[0].shown)
        self.assertFalse(self.recent.exists())

    @unittest.skipIf(os.name == "nt", "the lock test uses POSIX flock semantics")
    def test_a_project_already_open_is_said_in_the_window(self) -> None:
        original = self.webview.create_window

        def create(title: str, **kwargs: object):  # type: ignore[no-untyped-def]
            window = original(title, **kwargs)
            window.dialog_answer = [str(self.project)]
            return window

        self.webview.create_window = create  # type: ignore[method-assign]
        with project_lock(lock_path_for(self.project, self.state_dir)):
            code, _out, _err = self._launch()
        self.assertEqual(code, 0)
        window = self.webview.windows[0]
        self.assertTrue(window.shown)
        self.assertTrue(any("already open" in html for html in window.html))
        window.events.loaded.handlers[-1]()  # the one that keeps links out
        self.assertEqual(window.loads, [], "the app must not load over the message")

    def test_a_port_failure_shows_the_startup_error_window_and_exits_1(self) -> None:
        remember(self.recent, self.project)
        with mock.patch(
            "cli.native.server.start_server", side_effect=OSError("address in use")
        ):
            code, _out, err = self._launch()
        self.assertEqual(code, 1)
        self.assertEqual(len(self.webview.windows), 1)
        shown = self.webview.windows[0].kwargs.get("html", "")
        self.assertIn("could not start", shown)
        self.assertIn("address in use", shown)
        self.assertIn("app.log", shown)
        self.assertEqual(err, "")

    def test_a_port_failure_from_a_terminal_prints_the_error_and_exits_1(self) -> None:
        with mock.patch(
            "cli.native.server.start_server", side_effect=OSError("address in use")
        ):
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = native_command.run_app(
                    approval_timeout_s=5.0, debug=False, chat_argv=[]
                )
        self.assertEqual(code, 1)
        self.assertIn("could not start", err.getvalue())
        self.assertEqual(self.webview.windows, [])


if __name__ == "__main__":
    unittest.main()
