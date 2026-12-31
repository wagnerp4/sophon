"""The native window, with pywebview replaced by a fake: options, saved size, link policy, quit."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest import mock

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from cli.native import shell
from cli.native.shell import (
    BACKGROUND_COLOUR,
    MISSING_SHELL_MESSAGE,
    ShellMissing,
    WindowCloser,
    load_webview,
    run_window,
)
from cli.native.state import MIN_SIZE, WindowGeometry, load_geometry

START_URL = "http://127.0.0.1:51234/?shell=app#token=t0k3n"
PORT = 51234


class _Event:
    def __init__(self) -> None:
        self.handlers: list = []

    def __iadd__(self, handler):  # type: ignore[no-untyped-def]
        self.handlers.append(handler)
        return self

    def fire(self, *args: object) -> None:
        for handler in list(self.handlers):
            handler(*args)


class _Events:
    def __init__(self) -> None:
        self.resized = _Event()
        self.moved = _Event()
        self.loaded = _Event()
        self.shown = _Event()


class FakeWindow:
    def __init__(self, title: str, **kwargs: object) -> None:
        self.title = title
        self.kwargs = kwargs
        self.events = _Events()
        self.current_url = ""
        self.loads: list[str] = []
        self.destroyed = False
        self.shown = False
        self.html: list[str] = []
        self.dialog_answer: list[str] | None = None
        self.dialog_calls: list[tuple[object, str]] = []

    def get_current_url(self) -> str:
        return self.current_url

    def load_url(self, url: str) -> None:
        self.loads.append(url)

    def destroy(self) -> None:
        self.destroyed = True

    def show(self) -> None:
        self.shown = True

    def load_html(self, html: str, base_uri: str = "file:///") -> None:
        self.html.append(html)
        self.current_url = base_uri

    def create_file_dialog(
        self, dialog_type: object, directory: str = "", **_: object
    ) -> list[str] | None:
        self.dialog_calls.append((dialog_type, directory))
        return self.dialog_answer


class FakeWebview(ModuleType):
    FileDialog = SimpleNamespace(FOLDER=20)
    errors = SimpleNamespace(WebViewException=RuntimeError)

    def __init__(self) -> None:
        super().__init__("webview")
        self.windows: list[FakeWindow] = []
        self.start_debug: list[bool] = []
        self.started_with: list[tuple[object, tuple]] = []
        self.started_gui: list[object] = []
        self.started_icon: list[str | None] = []

    def create_window(self, title: str, **kwargs: object) -> FakeWindow:
        window = FakeWindow(title=title, **kwargs)
        self.windows.append(window)
        return window

    def start(
        self,
        func: object = None,
        args: tuple = (),
        debug: bool = False,
        gui: object = None,
        icon: str | None = None,
    ) -> None:
        self.started_icon.append(icon)
        self.start_debug.append(debug)
        self.started_gui.append(gui)
        if func is not None:
            self.started_with.append((func, args))
            func(*args)


class WindowOptionTests(unittest.TestCase):
    def setUp(self) -> None:
        self._dir = tempfile.TemporaryDirectory()
        self.save_path = Path(self._dir.name) / "window.json"
        self.webview = FakeWebview()

    def tearDown(self) -> None:
        self._dir.cleanup()

    def _open(
        self, geometry: WindowGeometry | None = None, debug: bool = False
    ) -> FakeWindow:
        run_window(
            self.webview,
            start_url=START_URL,
            app_port=PORT,
            geometry=geometry or WindowGeometry(),
            save_path=self.save_path,
            debug=debug,
            closer=WindowCloser(),
        )
        return self.webview.windows[0]

    def test_the_window_is_sophon_on_the_app_page_with_a_dark_background(self) -> None:
        window = self._open()
        self.assertEqual(window.title, "Sophon")
        self.assertEqual(window.kwargs["url"], START_URL)
        self.assertEqual(window.kwargs["background_color"], BACKGROUND_COLOUR)
        self.assertEqual(BACKGROUND_COLOUR, "#0b0d11")

    def test_the_window_keeps_the_native_selection_and_no_drag_by_body(self) -> None:
        window = self._open()
        self.assertFalse(window.kwargs["easy_drag"])
        self.assertTrue(window.kwargs["text_select"])
        self.assertFalse(window.kwargs["zoomable"])
        self.assertFalse(window.kwargs["confirm_close"])
        self.assertEqual(window.kwargs["min_size"], MIN_SIZE)

    def test_the_saved_size_and_position_open_the_window(self) -> None:
        window = self._open(WindowGeometry(width=1500, height=950, x=80, y=30))
        self.assertEqual(
            (
                window.kwargs["width"],
                window.kwargs["height"],
                window.kwargs["x"],
                window.kwargs["y"],
            ),
            (1500, 950, 80, 30),
        )

    def test_linux_uses_the_qt_backend_the_extra_installs(self) -> None:
        with mock.patch.object(shell.sys, "platform", "linux"):
            self._open()
        self.assertEqual(self.webview.started_gui, ["qt"])

    def test_other_systems_use_their_own_webview(self) -> None:
        with mock.patch.object(shell.sys, "platform", "darwin"):
            self._open()
        self.assertEqual(self.webview.started_gui, [None])

    def test_macos_shows_the_sophon_icon_in_the_dock(self) -> None:
        for platform, name in (("darwin", "sophon-macos-1024.png"), ("linux", None)):
            with (
                self.subTest(platform=platform),
                mock.patch.object(shell.sys, "platform", platform),
            ):
                self.webview.started_icon.clear()
                self._open()
                shell.show_startup_error(self.webview, "<p>no</p>")
                self.assertEqual(
                    [icon and Path(icon).name for icon in self.webview.started_icon],
                    [name, name],
                )
                for icon in filter(None, self.webview.started_icon):
                    self.assertTrue(Path(icon).is_file())

    def test_the_dev_tools_stay_off_unless_the_debug_flag_is_set(self) -> None:
        self._open()
        self.assertEqual(self.webview.start_debug, [False])
        self.webview.start_debug.clear()
        self.webview.windows.clear()
        self._open(debug=True)
        self.assertEqual(self.webview.start_debug, [True])


class WindowEventTests(unittest.TestCase):
    def setUp(self) -> None:
        self._dir = tempfile.TemporaryDirectory()
        self.save_path = Path(self._dir.name) / "window.json"
        self.webview = FakeWebview()
        # The fake window has no native frame to style.
        frame = mock.patch.object(shell, "_macos")
        self.macos = frame.start()
        self.addCleanup(frame.stop)

    def tearDown(self) -> None:
        self._dir.cleanup()

    def test_only_macos_gets_the_page_under_the_title_bar(self) -> None:
        for platform, calls in (("darwin", 1), ("linux", 0), ("win32", 0)):
            with self.subTest(platform=platform), mock.patch("sys.platform", platform):
                self.macos.reset_mock()
                self.webview.windows.clear()
                window = self._open()
                window.current_url = START_URL
                window.events.shown.fire()
                window.events.loaded.fire()
                macos = self.macos.return_value
                self.assertEqual(macos.extend_under_title_bar.call_count, calls)
                self.assertEqual(macos.add_drag_strip.call_count, calls)

    def _open(self) -> FakeWindow:
        run_window(
            self.webview,
            start_url=START_URL,
            app_port=PORT,
            geometry=WindowGeometry(),
            save_path=self.save_path,
            debug=False,
            closer=WindowCloser(),
        )
        return self.webview.windows[0]

    def test_a_resize_is_saved_and_reopened(self) -> None:
        window = self._open()
        window.events.resized.fire(1500, 950)
        self.assertEqual(load_geometry(self.save_path).width, 1500)
        self.assertEqual(load_geometry(self.save_path).height, 950)

    def test_a_move_is_saved_and_keeps_the_size(self) -> None:
        window = self._open()
        window.events.resized.fire(1100, 720)
        window.events.moved.fire(40, 60)
        saved = load_geometry(self.save_path)
        self.assertEqual(
            (saved.width, saved.height, saved.x, saved.y), (1100, 720, 40, 60)
        )

    def test_macos_float_positions_are_saved_as_whole_numbers(self) -> None:
        window = self._open()
        window.events.moved.fire(224.0, 129.5)
        saved = load_geometry(self.save_path)
        self.assertEqual((saved.x, saved.y), (224, 130))

    @unittest.skipUnless(sys.platform == "darwin", "the macOS menu bar name")
    def test_the_process_is_named_sophon_in_the_menu_bar(self) -> None:
        try:
            from Foundation import NSBundle
        except ImportError:
            self.skipTest("needs the app extra")
        shell.name_macos_app()
        bundle = NSBundle.mainBundle()
        info = bundle.localizedInfoDictionary() or bundle.infoDictionary()
        self.assertEqual(info["CFBundleName"], "Sophon")
        self.assertIn("dictate", bundle.infoDictionary()["NSMicrophoneUsageDescription"])

    def test_the_app_page_loads_and_nothing_else_happens(self) -> None:
        window = self._open()
        window.current_url = START_URL
        with mock.patch.object(shell.webbrowser, "open") as opened:
            window.events.loaded.fire()
        self.assertEqual(window.loads, [])
        opened.assert_not_called()

    def test_a_web_link_opens_in_the_system_browser_and_the_window_goes_back(
        self,
    ) -> None:
        window = self._open()
        window.current_url = "https://example.org/page"
        with mock.patch.object(shell.webbrowser, "open") as opened:
            window.events.loaded.fire()
        opened.assert_called_once_with("https://example.org/page")
        self.assertEqual(window.loads, [START_URL])

    def test_a_non_web_address_is_refused_and_the_window_goes_back(self) -> None:
        window = self._open()
        window.current_url = "file:///etc/passwd"
        with (
            mock.patch.object(shell.webbrowser, "open") as opened,
            self.assertLogs("cli.native.shell", level="WARNING"),
        ):
            window.events.loaded.fire()
        opened.assert_not_called()
        self.assertEqual(window.loads, [START_URL])


class QuitAndMissingShellTests(unittest.TestCase):
    def test_a_close_request_destroys_the_window_and_is_safe_without_one(self) -> None:
        closer = WindowCloser()
        closer.request_close()
        window = FakeWindow("Sophon")
        closer.window = window
        closer.request_close()
        self.assertTrue(window.destroyed)

    def test_the_icon_asks_for_attention(self) -> None:
        closer = shell.WindowCloser()
        closer.ask_for_attention(1, True)  # no window yet
        closer.window = FakeWindow("Sophon")
        macos = mock.Mock()
        with (
            mock.patch.object(shell.sys, "platform", "darwin"),
            mock.patch.object(shell, "_macos", return_value=macos),
        ):
            closer.ask_for_attention(2, True)
            closer.ask_for_attention(0, False)
        self.assertEqual(
            macos.show_at_dock.call_args_list, [mock.call(2, True), mock.call(0, False)]
        )
        with (
            mock.patch.object(shell.sys, "platform", "linux"),
            mock.patch.object(shell.subprocess, "run", side_effect=FileNotFoundError) as run,
        ):
            closer.ask_for_attention(0, False)
            run.assert_not_called()
            closer.ask_for_attention(1, True)
            run.assert_called_once()
            self.assertEqual(run.call_args.args[0][:3], ["notify-send", "--app-name=Sophon", "Sophon"])
            self.assertEqual(run.call_args.kwargs["timeout"], 5)

    def test_the_taskbar_entry_flashes_on_windows(self) -> None:
        import ctypes

        told = []
        window = mock.Mock()
        window.native.Handle.ToInt64.return_value = 0x1_2345_6789
        windll = mock.Mock()

        def flash(info: object) -> None:
            told.append((info._obj.hwnd, info._obj.dwFlags))  # type: ignore[attr-defined]

        windll.user32.FlashWindowEx.side_effect = flash
        closer = shell.WindowCloser()
        closer.window = window
        with (
            mock.patch.object(shell.sys, "platform", "win32"),
            mock.patch.object(ctypes, "windll", windll, create=True),
        ):
            closer.ask_for_attention(1, True)
            closer.ask_for_attention(0, False)
        self.assertEqual(told, [(0x1_2345_6789, 15)])

    @unittest.skipUnless(sys.platform == "darwin", "the Dock is on macOS")
    def test_the_dock_shows_a_number_and_jumps_for_news(self) -> None:
        try:
            from cli.native import macos
        except ImportError:
            self.skipTest("pyobjc is not installed")
        app = mock.Mock()
        with mock.patch.object(macos, "NSApplication") as known:
            known.sharedApplication.return_value = app
            macos._show_at_dock(3, True)
            macos._show_at_dock(0, False)
        labels = [call.args[0] for call in app.dockTile().setBadgeLabel_.call_args_list]
        self.assertEqual(labels, ["3", None])
        app.requestUserAttention_.assert_called_once()

    def test_a_missing_webview_names_the_install_command(self) -> None:
        with (
            mock.patch.object(shell, "name_macos_app"),
            mock.patch.dict(sys.modules, {"webview": None}),
            self.assertRaises(ShellMissing) as caught,
        ):
            load_webview()
        self.assertEqual(str(caught.exception), MISSING_SHELL_MESSAGE)
        self.assertIn("uv sync --extra app", str(caught.exception))
        self.assertIn("sophon-cli serve", str(caught.exception))

    def test_the_webview_module_is_returned_when_installed(self) -> None:
        fake = FakeWebview()
        # A first PyObjC import inside patch.dict would be undone, and objc cannot load twice.
        with (
            mock.patch.object(shell, "name_macos_app"),
            mock.patch.dict(sys.modules, {"webview": fake}),
        ):
            self.assertIs(load_webview(), fake)


if __name__ == "__main__":
    unittest.main()
