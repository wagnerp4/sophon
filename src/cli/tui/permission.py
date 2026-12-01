from __future__ import annotations

from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.events import Key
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

    #permission-body {
        height: auto;
        max-height: 24;
        overflow-y: auto;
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
        self._drawn = False

    def _choose(self, choice: str) -> None:
        if self._chosen:
            return
        self._chosen = True
        self.dismiss(choice)

    def on_screen_resume(self) -> None:
        self.call_after_refresh(self._open)

    def on_screen_suspend(self) -> None:
        self._drawn = False

    def _open(self) -> None:
        self._drawn = True

    def on_key(self, event: Key) -> None:
        if not self._drawn:
            return
        arrow = event.key in ("left", "right")
        choice = _KEYS.get(event.key)
        if event.key == "enter":
            choice = _DECISIONS[self._selected]
        if not (arrow or choice):
            return
        event.stop()
        event.prevent_default()
        if arrow:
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
            yield Static("Harness permission", id="permission-title")
            yield Static(
                format_permission_prompt(
                    self._request,
                    once=keys.get("permission_once") or "1",
                    persist=keys.get("permission_persist") or "2",
                    deny=keys.get("permission_deny") or "3",
                ),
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
