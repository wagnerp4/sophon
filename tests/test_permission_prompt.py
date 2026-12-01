"""The permission prompt starts on decline and takes keys in the order they arrived."""

from __future__ import annotations

import importlib.util
import sys
import unittest
from pathlib import Path
from typing import Any

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from harness.approval import (
    DECISION_DENY,
    DECISION_ONCE,
    DECISION_PERSIST,
    PermissionRequest,
)

HAS_TEXTUAL = importlib.util.find_spec("textual") is not None


def _prompt() -> Any:
    from cli.tui.permission import PermissionPrompt

    return PermissionPrompt(PermissionRequest("shell_exec", "touch x", ["r"]))


def _key(name: str, time: float) -> Any:
    from textual.events import Key

    character = name if len(name) == 1 else None
    event = Key(name, character)
    event.time = time
    return event


@unittest.skipUnless(HAS_TEXTUAL, "needs the tui extra")
class PermissionPromptTests(unittest.IsolatedAsyncioTestCase):
    async def _choices(self, *keys: tuple[float, str], click: str = "") -> list[str]:
        """Choices after keys that arrived this many seconds after the prompt was drawn.

        They are posted together, the way a busy UI thread finds them in its queue.
        """
        from textual.app import App

        choices: list[str] = []
        app = App()
        async with app.run_test(size=(80, 40)) as pilot:
            prompt = _prompt()
            await app.push_screen(prompt, choices.append)
            await pilot.pause()
            self.assertTrue(prompt._drawn)
            opened = 0.0
            self.assertIsNone(app.focused)
            self.assertFalse(any(b.can_focus for b in prompt.query("Button")))
            for after, name in keys:
                app.post_message(_key(name, opened + after))
            await pilot.pause()
            if click:
                await pilot.click(click)
            await pilot.pause()
        return choices

    async def test_enter_declines_by_default(self) -> None:
        self.assertEqual(await self._choices((2, "enter")), [DECISION_DENY])
        self.assertEqual(await self._choices((2, "tab"), (4, "enter")), [DECISION_DENY])

    async def test_deliberate_keys_still_approve(self) -> None:
        cases = [
            ([(1, "1")], DECISION_ONCE),
            ([(1, "2")], DECISION_PERSIST),
            ([(0.1, "x"), (0.9, "1")], DECISION_ONCE),
            ([(1, "left"), (2, "enter")], DECISION_PERSIST),
            ([(1, "left"), (1.1, "left"), (2, "enter")], DECISION_ONCE),
            ([(1, "right"), (2, "enter")], DECISION_ONCE),
        ]
        for keys, expected in cases:
            with self.subTest(keys=keys):
                self.assertEqual(await self._choices(*keys), [expected])
        self.assertEqual(await self._choices(click="#permission-once"), [DECISION_ONCE])

    async def test_key_before_mount_is_harmless(self) -> None:
        prompt = _prompt()
        for name in ("enter", "1", "2", "3", "escape"):
            prompt.on_key(_key(name, 1e12))
        self.assertFalse(prompt._chosen)


if __name__ == "__main__":
    unittest.main()
