from __future__ import annotations

from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.events import Key, Paste
from textual.message import Message
from textual.screen import ModalScreen
from textual.widgets import Button, Static

from harness.approval import DECISION_DENY, DECISION_ONCE, DECISION_PERSIST, PermissionRequest
from harness.prompt import format_permission_prompt

_BUTTONS = (
    ("permission-once", "permission_once", "this time", "primary", DECISION_ONCE),
    ("permission-persist", "permission_persist", "allow-list", "success", DECISION_PERSIST),
    ("permission-deny", "permission_deny", "decline", "warning", DECISION_DENY),
)
_DECISIONS = {button_id: decision for button_id, _a, _l, _v, decision in _BUTTONS}
_ORDER = tuple(_DECISIONS)
_KEYS = {"1": DECISION_ONCE, "2": DECISION_PERSIST, "3": DECISION_DENY, "escape": DECISION_DENY}
# Keys that move through details too long for the screen. They decide nothing.
_SCROLL = {
    "up": "scroll_up",
    "down": "scroll_down",
    "pageup": "scroll_page_up",
    "pagedown": "scroll_page_down",
    "home": "scroll_home",
    "end": "scroll_end",
}
# Rows of the dialog besides the details: border, padding, title, buttons, hints and margins.
_FIXED_ROWS = 11
_TITLE = "Harness permission"

# The prompt takes the keyboard while the user may be typing in the chat input. Keys that could
# approve count only after the keyboard has been quiet for this long.
QUIET_SECONDS = 0.7


class PermissionPrompt(ModalScreen[str]):
    # Nothing here takes focus and no key has a binding, so every key reaches on_key in the order
    # it was typed. A binding or a focused button would be handled ahead of queued text.
    AUTO_FOCUS = ""

    DEFAULT_CSS = """
    PermissionPrompt {
        align: center middle;
        background: $background 60%;
    }

    #permission-dialog {
        width: 72;
        max-width: 90%;
        height: auto;
        max-height: 90%;
        border: thick $primary;
        background: $surface;
        padding: 1 2;
    }

    #permission-title {
        text-style: bold;
        margin-bottom: 1;
    }

    #permission-details {
        height: auto;
    }

    #permission-body {
        height: auto;
    }

    #permission-buttons {
        height: auto;
        margin-top: 1;
        align: center middle;
    }

    #permission-buttons Button {
        margin: 0 1;
        min-width: 16;
    }

    #permission-buttons Button.-selected {
        text-style: bold reverse;
    }

    #permission-hints {
        height: 1;
        align: center middle;
    }

    .permission-hint {
        width: 16;
        height: 1;
        content-align: center middle;
        margin: 0 1;
    }
    """

    def __init__(self, request: PermissionRequest) -> None:
        super().__init__()
        self._request = request
        self._chosen = False
        self._selected = "permission-deny"
        self._last_key: float | None = None  # None until the prompt has been drawn
        self._last_was_arrow = False

    def _choose(self, choice: str) -> None:
        if self._chosen:
            return
        self._chosen = True
        self.dismiss(choice)

    def on_screen_resume(self) -> None:
        self.call_after_refresh(self._open)

    def on_screen_suspend(self) -> None:
        self._last_key = None

    def _open(self) -> None:
        self._last_key = Message().time  # the clock that key events carry
        self._last_was_arrow = False

    def on_paste(self, event: Paste) -> None:
        if self._last_key is not None:
            self._last_key = max(self._last_key, event.time)
            self._last_was_arrow = False

    def on_mount(self) -> None:
        self._fit()

    def on_resize(self) -> None:
        self._fit()

    def _fit(self) -> None:
        """The details get what the screen leaves, so the buttons and the end of the details stay
        reachable: a long text would push the buttons off a small screen and hide its own end."""
        room = int(self.size.height * 0.9) - _FIXED_ROWS
        self.query_one("#permission-details", VerticalScroll).styles.max_height = max(3, room)
        self.call_after_refresh(self._say_if_cut)

    def _say_if_cut(self) -> None:
        cut = self.query_one("#permission-details", VerticalScroll).max_scroll_y > 0
        # Short enough for one line on a narrow screen, where a wrapped title pushes the hints out.
        self.query_one("#permission-title", Static).update(_TITLE + (" (more: up/down)" if cut else ""))

    def on_key(self, event: Key) -> None:
        if self._last_key is None:
            return
        if event.key in _SCROLL:
            event.stop()
            event.prevent_default()
            # Scrolling is typing too: an answer key right after it stays type-ahead.
            self._last_key = max(self._last_key, event.time)
            self._last_was_arrow = False
            getattr(self.query_one("#permission-details", VerticalScroll), _SCROLL[event.key])(animate=False)
            return
        # Arrival time, not now: the event may have waited in the queue.
        typed_ahead = event.time - self._last_key < QUIET_SECONDS
        self._last_key = max(self._last_key, event.time)
        arrow = event.key in ("left", "right")
        arrow_again = arrow and self._last_was_arrow
        self._last_was_arrow = arrow and (arrow_again or not typed_ahead)
        choice = _KEYS.get(event.key)
        if event.key == "enter":
            choice = _DECISIONS[self._selected]
        if not (arrow or choice):
            return
        event.stop()
        event.prevent_default()
        if event.key in _KEYS and choice == DECISION_DENY:
            self._choose(DECISION_DENY)
        elif typed_ahead and not arrow_again:
            self.query_one("#permission-title", Static).update(
                "Harness permission: key ignored, pause a moment and press it again"
            )
        elif arrow:
            step = 1 if event.key == "right" else -1
            index = _ORDER.index(self._selected) + step
            self._select(_ORDER[index % len(_ORDER)])
        elif choice:
            self._choose(choice)

    def _select(self, button_id: str) -> None:
        self._selected = button_id
        for name in _ORDER:
            self.query_one("#" + name, Button).set_class(name == button_id, "-selected")

    def _keys(self) -> dict[str, str]:
        from cli.tui.keybinds import format_key_compact, permission_keys

        raw = permission_keys()
        return {name: format_key_compact(key) or key for name, key in raw.items()}

    def compose(self) -> ComposeResult:
        keys = self._keys()
        with Vertical(id="permission-dialog"):
            yield Static(_TITLE, id="permission-title")
            with VerticalScroll(id="permission-details", can_focus=False):
                yield Static(
                    format_permission_prompt(
                        self._request,
                        once=keys.get("permission_once") or "1",
                        persist=keys.get("permission_persist") or "2",
                        deny=keys.get("permission_deny") or "3",
                    ),
                    markup=False,  # the request holds model text: "[/]" would end the app, a style could hide a part
                    id="permission-body",
                )
            with Horizontal(id="permission-buttons"):
                for button_id, _action, label, variant, _decision in _BUTTONS:
                    button = Button(label, id=button_id, variant=variant)
                    button.can_focus = False
                    button.set_class(button_id == self._selected, "-selected")
                    yield button
            with Horizontal(id="permission-hints"):
                for _button_id, action, _label, _variant, _decision in _BUTTONS:
                    yield Static(keys.get(action) or "-", classes="permission-hint")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        choice = _DECISIONS.get(event.button.id or "")
        if choice:
            self._choose(choice)
