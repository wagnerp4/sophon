"""Stop reaches every part of a turn: the prompt hook, automatic compaction and a late approval."""

from __future__ import annotations

import contextlib
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from backend.cancellable import RequestCancelled
from cli import chat
from cli.approval_registry import ApprovalRegistry
from cli.serve.bus import EventBus
from cli.serve.engine import chat_engine_factory
from cli.serve.sessions import Session
from cli.session_io import bound_session
from cli.terminal import parse_chat_argv
from harness.approval import PermissionRequest


def _request() -> PermissionRequest:
    return PermissionRequest(
        tool="shell_exec",
        summary="ls",
        persist_rules=[],
        cwd=".",
        workspace=".",
        reason="",
    )


class StopTests(unittest.TestCase):
    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(scratch.name)
        env = {
            "SOPHON_CHAT_BACKEND": "ollama",
            "SOPHON_EVENT_LOG": "0",
            "SOPHON_MEMORY_DB": "off",
        }
        self.approvals = ApprovalRegistry(5.0)
        self.bus = EventBus()
        with (
            mock.patch.dict(os.environ, env),
            mock.patch("cli.chat._pick_default_server_model", return_value="m"),
            contextlib.redirect_stderr(None),
        ):
            self.engine = chat_engine_factory(parse_chat_argv([]))(
                self.bus, self.approvals
            )
        self.addCleanup(self.engine.close)
        self.state = self.engine._state

    def test_an_approval_that_opens_after_the_stop_is_denied_at_once(self) -> None:
        self.state.turn_cancel.set()
        started = time.monotonic()
        with bound_session(self.state):
            self.assertEqual(chat._ask_permission(_request()), "deny")
        self.assertLess(time.monotonic() - started, 2)
        self.assertEqual(self.approvals.pending_ids(), [])

    def test_a_stop_during_automatic_compaction_ends_the_turn(self) -> None:
        self.state.messages.append({"role": "user", "content": "hi"})
        with (
            mock.patch.object(chat, "_compact_auto_on", return_value=True),
            mock.patch.object(chat, "_run_compact", side_effect=RequestCancelled),
            mock.patch.object(chat, "_run_tool_loop") as loop,
        ):
            chat.run_chat_generation(self.state)
        loop.assert_not_called()
        self.assertFalse(
            [item for item in self.state.messages if item["role"] == "user"]
        )

    def test_a_stop_before_the_model_is_asked_still_counts(self) -> None:
        in_hook, go_on = threading.Event(), threading.Event()
        seen: list[bool] = []

        def slow_hook(*_args: object) -> None:
            in_hook.set()
            go_on.wait(5)

        session = Session("s", "t", "", self.bus, self.approvals, self.engine)
        with (
            mock.patch.object(chat, "apply_prompt_hook", slow_hook),
            mock.patch.object(
                chat,
                "_run_generation",
                lambda state: seen.append(state.turn_cancel.is_set()),
            ),
        ):
            session.submit("hi")
            self.assertTrue(in_hook.wait(5))
            self.assertTrue(session.interrupt())
            go_on.set()
            deadline = time.monotonic() + 5
            while session.running and time.monotonic() < deadline:
                time.sleep(0.01)
        self.assertEqual(seen, [True])

    def test_a_stop_does_not_outlive_its_turn(self) -> None:
        with mock.patch.object(
            chat, "_run_generation", lambda state: state.turn_cancel.set()
        ):
            chat.run_chat_generation(self.state)
        self.assertFalse(self.state.turn_cancel.is_set())


if __name__ == "__main__":
    unittest.main()
