"""The macOS window frame: the page fills the window, and a clear strip at the top moves it.

Imported only on macOS, once pywebview has loaded: it needs PyObjC.
"""

from __future__ import annotations

from typing import Any

from AppKit import (
    NSAppearance,
    NSAppearanceNameDarkAqua,
    NSApplication,
    NSColor,
    NSInformationalRequest,
    NSMakeRect,
    NSView,
    NSViewMaxYMargin,
    NSViewWidthSizable,
    NSWindowStyleMaskFullSizeContentView,
    NSWindowTitleHidden,
)
from PyObjCTools import AppHelper

# The height of the system's title bar; body.mac in app.css leaves the same room.
STRIP_HEIGHT = 28


class SophonDragStrip(NSView):
    """Does what a title bar does: a drag moves the window, a double click zooms it."""

    def mouseDown_(self, event: Any) -> None:
        if event.clickCount() == 2:
            self.window().performZoom_(None)
        else:
            self.window().performWindowDragWithEvent_(event)


def extend_under_title_bar(window: Any) -> None:
    """Let the page fill the window under a clear title bar. Safe to call from any thread."""
    AppHelper.callAfter(_extend, window.native)


def add_drag_strip(window: Any) -> None:
    """Lay the strip over the page once; a reload keeps it. Safe to call from any thread.

    Call it when the page has loaded: only then does pywebview put the web view in the window. The
    web view takes the clicks of the title bar above it, so the strip has to lie on the web view.
    """
    AppHelper.callAfter(_add_strip, window.native.contentView())


def show_at_dock(count: int, news: bool) -> None:
    """A number at the app's icon in the Dock, none for 0; news: the icon also jumps once. macOS
    leaves that out while the app is in front. Safe to call from any thread."""
    AppHelper.callAfter(_show_at_dock, count, news)


def _show_at_dock(count: int, news: bool) -> None:
    app = NSApplication.sharedApplication()
    app.dockTile().setBadgeLabel_(str(count) if count else None)
    if news:
        app.requestUserAttention_(NSInformationalRequest)


def _extend(native: Any) -> None:
    frame = native.frame()
    native.setStyleMask_(native.styleMask() | NSWindowStyleMaskFullSizeContentView)
    native.setTitlebarAppearsTransparent_(True)
    native.setTitleVisibility_(NSWindowTitleHidden)
    native.setAppearance_(NSAppearance.appearanceNamed_(NSAppearanceNameDarkAqua))
    content = native.contentView()
    # pywebview paints the title bar in the system's window colour.
    content.superview().subviews().lastObject().setBackgroundColor_(
        NSColor.clearColor()
    )
    native.setFrame_display_(frame, True)


def _add_strip(content: Any) -> None:
    if any(isinstance(view, SophonDragStrip) for view in content.subviews()):
        return
    size = content.bounds().size
    strip = SophonDragStrip.alloc().initWithFrame_(
        NSMakeRect(0, size.height - STRIP_HEIGHT, size.width, STRIP_HEIGHT)
    )
    # The web view counts from its top, so the room that grows is below the strip. pywebview's
    # addSubview_ turns the frame above, counted from the bottom, into those coordinates.
    strip.setAutoresizingMask_(NSViewWidthSizable | NSViewMaxYMargin)
    content.addSubview_(strip)
