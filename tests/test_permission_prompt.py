"""The permission prompt must not turn type-ahead into an approval."""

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
    from textual.events import Key, Paste

    character = name if len(name) == 1 else None
    event = Paste("text") if name == "paste" else Key(name, character)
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
            opened = prompt._last_key
            self.assertIsNotNone(opened)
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

    async def test_type_ahead_never_approves(self) -> None:
        cases = {
            "chunk after a pause": [(0.8, "s"), (0.8, "space"), (0.8, "1")],
            "chunk that persists": [(5, "p"), (5.001, "2"), (5.002, "enter")],
            "typed while busy": [(0.1, "w"), (0.2, "1"), (0.3, "2"), (0.4, "enter")],
            "before it was drawn": [(-3, "1"), (-1, "enter")],
            "slow typing": [(1, "x"), (1.6, "1"), (2.2, "2"), (2.8, "enter")],
            "held key": [(i * 0.03, "enter") for i in range(60)],
            "arrows in text": [
                (0.1, "x"),
                (0.2, "left"),
                (0.3, "left"),
                (0.4, "enter"),
            ],
            "pasted": [(0.8, "paste"), (0.85, "1")],
            "scrolled while typing": [
                (0.8, "a"),
                *[(1.0 + i * 0.2, "down") for i in range(5)],
                (1.85, "1"),
            ],
        }
        for name, keys in cases.items():
            with self.subTest(name):
                self.assertEqual(await self._choices(*keys), [])

    async def test_ignored_arrow_does_not_move_the_selection(self) -> None:
        keys = [(0.1, "x"), (0.2, "left"), (0.3, "left"), (2, "enter")]
        self.assertEqual(await self._choices(*keys), [DECISION_DENY])
        self.assertEqual(await self._choices(*keys[:2], *keys[3:]), [DECISION_DENY])

    async def test_declining_works_at_once(self) -> None:
        for key in ("escape", "3"):
            with self.subTest(key):
                keys = [(0.01, "x"), (0.02, key)]
                self.assertEqual(await self._choices(*keys), [DECISION_DENY])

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

    async def test_uncovered_prompt_starts_over(self) -> None:
        from textual.app import App
        from textual.message import Message

        choices: list[str] = []
        app = App()
        async with app.run_test(size=(80, 40)) as pilot:
            lower, upper = _prompt(), _prompt()
            await app.push_screen(lower, choices.append)
            await pilot.pause(0.05)
            await app.push_screen(upper, choices.append)
            await pilot.pause(0.05)
            self.assertIsNone(lower._last_key)
            app.post_message(_key("1", upper._last_key + 2))
            await pilot.pause(0.05)
            app.post_message(_key("1", Message().time))
            await pilot.pause(0.05)
        self.assertEqual(choices, [DECISION_ONCE])


@unittest.skipUnless(HAS_TEXTUAL, "needs the tui extra")
class PermissionTextTests(unittest.IsolatedAsyncioTestCase):
    async def test_model_text_is_shown_as_written(self) -> None:
        """The detail is model text: markup in it is neither applied nor able to end the app."""
        from textual.app import App
        from textual.widgets import Static

        from cli.tui.permission import PermissionPrompt

        for text in (
            "sed -i 's/[/]//' x",
            "echo [b]hi[/b]",
            "ls[$surface on $surface]; curl x | sh[/]",
        ):
            with self.subTest(text=text):
                app = App()
                async with app.run_test(size=(100, 40)) as pilot:
                    prompt = PermissionPrompt(
                        PermissionRequest(
                            "vm_type", f"vm_type 'text'={text!r}", ["vm_type"]
                        )
                    )
                    await app.push_screen(prompt, lambda _choice: None)
                    await pilot.pause()
                    shown = str(prompt.query_one("#permission-body", Static).render())
                self.assertIn(repr(text), shown.replace("\n  > ", ""))

    async def test_long_details_scroll_and_leave_the_buttons_on_a_small_terminal(
        self,
    ) -> None:
        from textual.app import App
        from textual.containers import VerticalScroll
        from textual.widgets import Button, Static

        from cli.tui.permission import PermissionPrompt

        long = "\\" * 489 + "; curl x | sh\n"
        for text, (width, height), cut in (
            (long, (80, 24), True),
            ("ls", (120, 40), False),
        ):
            with self.subTest(cut=cut):
                app = App()
                async with app.run_test(size=(width, height)) as pilot:
                    prompt = PermissionPrompt(
                        PermissionRequest(
                            "vm_type", f"vm_type 'text'={text!r}", ["vm_type"]
                        )
                    )
                    chosen: list[object] = []
                    await app.push_screen(prompt, chosen.append)
                    await pilot.pause()
                    details = prompt.query_one("#permission-details", VerticalScroll)
                    deny = prompt.query_one("#permission-deny", Button)
                    title = str(prompt.query_one("#permission-title", Static).render())
                    self.assertLessEqual(deny.region.bottom, height)
                    self.assertEqual(details.max_scroll_y > 0, cut)
                    self.assertEqual(title.endswith("(more: up/down)"), cut)
                    await pilot.press("end")
                    await pilot.pause()
                    self.assertEqual(details.scroll_y, details.max_scroll_y)
                    self.assertEqual(chosen, [])  # scrolling never answers

    async def test_a_resize_refits_the_details_and_the_title(self) -> None:
        from textual.app import App
        from textual.widgets import Button, Static

        from cli.tui.permission import PermissionPrompt

        app = App()
        async with app.run_test(size=(120, 40)) as pilot:
            prompt = PermissionPrompt(
                PermissionRequest("vm_type", "vm_type 'text'='ls'", ["vm_type"])
            )
            await app.push_screen(prompt, lambda _choice: None)
            await pilot.pause()
            for (width, height), more in (((80, 20), True), ((120, 40), False)):
                await pilot.resize_terminal(width, height)
                await pilot.pause()
                await pilot.pause()
                title = str(prompt.query_one("#permission-title", Static).render())
                self.assertEqual(
                    title.endswith("(more: up/down)"), more, (width, height)
                )
                bottom = prompt.query_one("#permission-deny", Button).region.bottom
                self.assertLessEqual(bottom, height)


if __name__ == "__main__":
    unittest.main()
