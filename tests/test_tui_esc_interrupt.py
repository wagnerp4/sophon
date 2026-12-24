"""Esc in the chat screen stops a running reply: the key sets the turn's cancel, and the tool loop obeys it."""

from __future__ import annotations

import asyncio
import importlib.util
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

HAS_TEXTUAL = importlib.util.find_spec("textual") is not None
_WAIT_S = 10.0


def _completion(text: str = "", calls: list | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        text=text,
        tool_calls=list(calls or []),
        finish_reason="stop",
        prompt_tokens=None,
        completion_tokens=None,
        reasoning=None,
    )


def _host_app(state: SimpleNamespace) -> object:
    """A bare Textual app that hands the chat screen a session state, as the real app does."""
    from textual.app import App

    from cli.tui.app import ChatScreen

    class _Host(App):
        def __init__(self) -> None:
            super().__init__()
            self.session_state = state

        def on_mount(self) -> None:
            self.push_screen(ChatScreen())

    return _Host()


@unittest.skipUnless(HAS_TEXTUAL, "needs the tui extra")
class EscInterruptKeyTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        # The chat's own startup paints the model status from the full app; the key path does not need it.
        patch = mock.patch(
            "cli.tui.app.ChatScreen.refresh_from_state", lambda self: None
        )
        patch.start()
        self.addCleanup(patch.stop)

    async def test_esc_while_a_reply_runs_sets_the_turn_cancel(self) -> None:
        state = SimpleNamespace(
            turn_cancel=threading.Event(), sst_mic=None, sst_busy=False
        )
        app = _host_app(state)
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.pause()
            app.screen._generating = True  # the worker sets this while a reply runs
            await pilot.press("escape")
            await pilot.pause()
            self.assertTrue(state.turn_cancel.is_set())

    async def test_esc_when_idle_leaves_the_turn_cancel_clear(self) -> None:
        state = SimpleNamespace(
            turn_cancel=threading.Event(), sst_mic=None, sst_busy=False
        )
        app = _host_app(state)
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.pause()
            await pilot.press("escape")
            await pilot.pause()
            self.assertFalse(state.turn_cancel.is_set())


@unittest.skipUnless(HAS_TEXTUAL, "needs the tui extra")
class EscStopsRunningTurnTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        patch = mock.patch(
            "cli.tui.app.ChatScreen.refresh_from_state", lambda self: None
        )
        patch.start()
        self.addCleanup(patch.stop)

    async def test_esc_during_a_tool_call_skips_the_rest_and_the_next_round(
        self,
    ) -> None:
        from backend.openai_compat import ToolCall
        from cli import agent_runtime
        from cli.chat_events import ChatEvents
        from cli.host.event_log import EventLog

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        events = ChatEvents(
            EventLog(Path(tmp.name) / "events.jsonl", "sess"), Path(tmp.name)
        )
        self.addCleanup(events.close)
        state = SimpleNamespace(
            quiet=True,
            tool_max_rounds=None,
            turn_cancel=threading.Event(),
            events=events,
            sst_mic=None,
            sst_busy=False,
        )
        app = _host_app(state)

        calls = [
            ToolCall(id="c1", name="shell_ls", arguments={"path": "a"}, parse_error=""),
            ToolCall(id="c2", name="shell_ls", arguments={"path": "b"}, parse_error=""),
        ]
        model_rounds: list[int] = []
        executed: list[str] = []
        tool_running = threading.Event()
        esc_pressed = threading.Event()

        def complete(
            _state: object, _messages: list, _tools: object
        ) -> SimpleNamespace:
            model_rounds.append(1)
            return (
                _completion("", calls)
                if len(model_rounds) == 1
                else _completion("never asked")
            )

        def execute(_state: object, call: object) -> str:
            executed.append(str(call.name))  # type: ignore[attr-defined]
            tool_running.set()
            esc_pressed.wait(_WAIT_S)  # the user presses Esc while this tool runs
            return "listed"

        def run_turn() -> object:
            return agent_runtime.run_tool_loop(
                state,
                [{"role": "user", "content": "go"}],
                tools=[{"type": "function"}],
                execute_tool=execute,
                complete_turn=complete,
            )

        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.pause()
            app.screen._generating = True
            turn = asyncio.create_task(asyncio.to_thread(run_turn))
            await asyncio.to_thread(tool_running.wait, _WAIT_S)
            await pilot.press("escape")
            esc_pressed.set()
            outcome = await turn

        self.assertEqual(
            executed, ["shell_ls"]
        )  # the second call in the round never ran
        self.assertEqual(len(model_rounds), 1)  # and no model round followed
        self.assertEqual(outcome.stop_reason, "cancelled")


if __name__ == "__main__":
    unittest.main()
