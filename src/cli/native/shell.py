"""The native window: pywebview on the system webview. Imported only when the app starts."""

from __future__ import annotations

import logging
import subprocess
import sys
import threading
import webbrowser
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from types import ModuleType
from typing import Any

from cli.native.install import MICROPHONE_REASON, PNG_MACOS_1024
from cli.native.links import LinkAction, decide_link
from cli.native.state import MIN_SIZE, WindowGeometry, save_geometry

WINDOW_TITLE = "Sophon"
# Painted before the page loads, so the window never flashes white.
BACKGROUND_COLOUR = "#0b0d11"
MISSING_SHELL_MESSAGE = (
    "sophon-cli app needs the native window support, which is not installed.\n"
    "Install it with:  uv sync --extra app   (or: pip install 'sophon[app]')\n"
    "Until then, `sophon-cli serve` opens the same page in your browser."
)

log = logging.getLogger(__name__)


class ShellMissing(RuntimeError):
    """The optional window dependency is not installed."""


def load_webview() -> ModuleType:
    """Import pywebview, or raise ShellMissing with the install command."""
    name_macos_app()
    try:
        import webview
    except ImportError as exc:
        raise ShellMissing(MISSING_SHELL_MESSAGE) from exc
    return webview


def name_macos_app() -> None:
    """Call the process Sophon in the menu bar when it was started from a terminal (macOS only).

    The menu takes its name from the main bundle, which is Python's there. pywebview copies the name
    when it is imported, so this runs first.
    """
    if sys.platform != "darwin":
        return
    try:
        from Foundation import NSBundle
    except ImportError:
        return  # no PyObjC: load_webview reports the missing extra
    bundle = NSBundle.mainBundle()
    info = bundle.localizedInfoDictionary() or bundle.infoDictionary()
    if info is not None:
        info["CFBundleName"] = WINDOW_TITLE
    # Without a reason in the main bundle the page is not offered a microphone at all.
    reasons = bundle.infoDictionary()
    if reasons is not None:
        reasons["NSMicrophoneUsageDescription"] = MICROPHONE_REASON


class WindowCloser:
    """Does what the page asks of the app window. Set once the window exists."""

    def __init__(self) -> None:
        self.window: Any = None

    def request_close(self) -> None:
        """Ask the window to close (Ctrl+Q off macOS). Safe to call from the server thread."""
        if self.window is not None:
            self.window.destroy()

    def ask_for_attention(self, count: int, news: bool) -> None:
        """Show at the app's icon that count chats want the user; news: one more than before.
        Safe to call from the server thread. It is a hint, so a system without it is no error."""
        if self.window is None:
            return
        if sys.platform == "darwin":
            _macos().show_at_dock(count, news)
        elif news and sys.platform == "win32":
            _flash(self.window)
        elif news:
            _send_message()


def _flash(window: Any) -> None:
    """Flash the taskbar entry until the window comes to the front."""
    import ctypes
    from ctypes import wintypes

    class FlashInfo(ctypes.Structure):
        _fields_ = (
            ("cbSize", wintypes.UINT),
            ("hwnd", wintypes.HWND),
            ("dwFlags", wintypes.DWORD),
            ("uCount", wintypes.UINT),
            ("dwTimeout", wintypes.DWORD),
        )

    until_in_front = 0x3 | 0xC  # FLASHW_ALL and FLASHW_TIMERNOFG
    handle = window.native.Handle.ToInt64()
    info = FlashInfo(ctypes.sizeof(FlashInfo), handle, until_in_front, 0, 0)
    ctypes.windll.user32.FlashWindowEx(ctypes.byref(info))


def _send_message() -> None:
    """A message of the Linux desktop, where its usual tool is installed."""
    argv = ["notify-send", "--app-name=Sophon", "Sophon", "A chat is ready or needs your answer."]
    try:
        subprocess.run(argv, timeout=5, check=False, capture_output=True)
    except (OSError, subprocess.SubprocessError):
        log.info("notify-send does not work here, so no message was shown")


WINDOWS_APP_ID = "dev.sophon.app"


def set_windows_app_id() -> None:
    """Group the taskbar entry under Sophon (Windows only; a no-op elsewhere)."""
    if sys.platform != "win32":
        return
    import ctypes

    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(WINDOWS_APP_ID)


def run_window(
    webview: ModuleType,
    *,
    start_url: str,
    app_port: int,
    geometry: WindowGeometry,
    save_path: Path,
    debug: bool,
    closer: WindowCloser,
    hidden: bool = False,
    on_ready: Callable[[Any], None] | None = None,
    first_url: str | None = None,
) -> None:
    """Open the window and block until it closes. Size and position are saved as they change.

    A hidden window with on_ready runs that function (with the window) on a background thread, and
    the window appears only when on_ready shows it. The double-click app uses this to ask for a
    project folder before anything else is shown. first_url is loaded in place of start_url; then
    on_ready loads that one.
    """
    state = {"geometry": geometry}
    window = webview.create_window(
        WINDOW_TITLE,
        url=first_url or start_url,
        width=geometry.width,
        height=geometry.height,
        x=geometry.x,
        y=geometry.y,
        min_size=MIN_SIZE,
        background_color=BACKGROUND_COLOUR,
        easy_drag=False,
        text_select=True,
        zoomable=False,
        confirm_close=False,
        hidden=hidden,
    )
    closer.window = window
    if sys.platform == "darwin":
        window.events.shown += lambda: _macos().extend_under_title_bar(window)
        window.events.loaded += lambda: _macos().add_drag_strip(window)

    changing = threading.Lock()

    def remember(**changes: float) -> None:
        # macOS reports positions as floats, and calls this from a new thread for each event.
        with changing:
            whole = {name: round(value) for name, value in changes.items()}
            state["geometry"] = replace(state["geometry"], **whole)
            save_geometry(save_path, state["geometry"])

    window.events.resized += lambda width, height: remember(width=width, height=height)
    window.events.moved += lambda x, y: remember(x=x, y=y)
    window.events.loaded += _keep_links_out(window, start_url, app_port)
    # The Linux extra installs the Qt backend, so pick it rather than let pywebview probe for GTK first.
    gui = "qt" if sys.platform.startswith("linux") else None
    if on_ready is None:
        webview.start(debug=debug, gui=gui, icon=dock_icon())
    else:
        webview.start(on_ready, (window,), debug=debug, gui=gui, icon=dock_icon())


def dock_icon() -> str | None:
    """The icon file for the running app on macOS, where the Dock would show Python's; else None."""
    return str(PNG_MACOS_1024) if sys.platform == "darwin" else None


def _macos() -> ModuleType:
    from cli.native import macos  # needs PyObjC, which only macOS has

    return macos


def show_startup_error(webview: ModuleType, html: str) -> None:
    """Show a page that says the app could not start. Blocks until the user closes it."""
    webview.create_window(
        WINDOW_TITLE,
        html=html,
        width=560,
        height=320,
        background_color=BACKGROUND_COLOUR,
    )
    webview.start(icon=dock_icon())


def _keep_links_out(window: Any, start_url: str, app_port: int) -> Callable[[], None]:
    """On each load: stay on the app's page; send other web links to the browser; refuse the rest."""

    def on_loaded() -> None:
        decision = decide_link(window.get_current_url() or "", app_port)
        if decision.action is LinkAction.STAY:
            return
        if decision.action is LinkAction.OPEN_EXTERNAL:
            webbrowser.open(decision.url)
        else:
            log.warning("refused to load a non-web address in the app window")
        window.load_url(start_url)

    return on_loaded
