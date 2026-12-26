from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

try:
    from cli import chat
except ImportError as exc:  # cli.chat imports the HF backend, which needs torch
    raise unittest.SkipTest(f"needs the heavy stack (torch): {exc}") from exc
from cli.session_io import (
    DEFAULT_IO,
    ChatIo,
    active_io,
    bound_io,
    bound_session,
    process_io,
    reset_process_io,
    session_io,
)


def _recording_io(lines: list[str]) -> ChatIo:
    def on_assistant(text: str, trace: object | None = None) -> None:
        lines.append(f"assistant:{text}")

    return ChatIo(emit=lines.append, on_assistant=on_assistant)


def _state() -> chat._SessionState:
    return chat._SessionState(processor=None, model=None, meta=None)


class SessionIoTest(unittest.TestCase):
    def tearDown(self) -> None:
        reset_process_io()

    def test_a_new_session_takes_the_process_default(self) -> None:
        lines: list[str] = []
        io = _recording_io(lines)
        chat.configure_chat_io(io)
        self.assertIs(_state().io, io)
        self.assertIs(process_io(), io)

    def test_reset_restores_the_terminal_defaults(self) -> None:
        chat.configure_chat_io(_recording_io([]))
        chat.reset_chat_io()
        self.assertIs(process_io(), DEFAULT_IO)
        self.assertIs(_state().io, DEFAULT_IO)

    def test_the_shim_routes_module_helpers_to_the_configured_io(self) -> None:
        lines: list[str] = []
        chat.configure_chat_io(_recording_io(lines))
        chat._emit("hello")
        self.assertEqual(lines, ["hello"])

    def test_a_bound_session_io_wins_over_the_process_default(self) -> None:
        process_lines: list[str] = []
        session_lines: list[str] = []
        chat.configure_chat_io(_recording_io(process_lines))
        owned = _recording_io(session_lines)
        with bound_io(owned):
            chat._emit("inside")
        chat._emit("outside")
        self.assertEqual(session_lines, ["inside"])
        self.assertEqual(process_lines, ["outside"])

    def test_two_sessions_in_one_process_do_not_share_an_io(self) -> None:
        first_lines: list[str] = []
        second_lines: list[str] = []
        first = _state()
        second = _state()
        first.io = _recording_io(first_lines)
        second.io = _recording_io(second_lines)
        with (
            mock.patch.object(chat, "apply_prompt_hook", lambda *_args: None),
            mock.patch.object(
                chat, "_run_generation", lambda state: chat._emit("turn")
            ),
        ):
            chat.run_chat_generation(second)
            chat.run_chat_generation(first)
        self.assertEqual(first_lines, ["turn"])
        self.assertEqual(second_lines, ["turn"])
        self.assertIs(session_io(first), first.io)

    def test_a_turn_runs_with_its_own_session_io_bound(self) -> None:
        state = _state()
        state.io = _recording_io([])
        seen: list[ChatIo] = []
        with (
            mock.patch.object(chat, "apply_prompt_hook", lambda *_args: None),
            mock.patch.object(
                chat, "_run_generation", lambda s: seen.append(active_io())
            ),
        ):
            chat.run_chat_generation(state)
        self.assertEqual(seen, [state.io])
        self.assertIs(active_io(), process_io())

    def test_a_state_without_an_io_gets_the_active_one(self) -> None:
        class Bare:
            pass

        with bound_io(DEFAULT_IO):
            self.assertIs(session_io(Bare()), DEFAULT_IO)


class AskPermissionTest(unittest.TestCase):
    def _state_with(
        self, io: ChatIo, timeout_s: float | None = None
    ) -> chat._SessionState:
        from cli.approval_registry import ApprovalRegistry

        state = _state()
        state.io = io
        state.approvals = ApprovalRegistry(timeout_s)
        return state

    def test_a_remote_answer_by_id_decides_the_request(self) -> None:
        state_box: dict[str, chat._SessionState] = {}

        def on_approval(pending) -> None:
            state_box["registry"].answer(pending.request_id, "once")

        state = self._state_with(
            ChatIo(
                emit=lambda _m: None,
                on_assistant=lambda *_a: None,
                on_approval=on_approval,
            )
        )
        state_box["registry"] = state.approvals
        with bound_session(state):
            self.assertEqual(chat._ask_permission(_shell_request()), "once")
        self.assertEqual(state.approvals.pending_ids(), [])

    def test_an_unanswered_remote_request_times_out_as_a_deny(self) -> None:
        io = ChatIo(
            emit=lambda _m: None,
            on_assistant=lambda *_a: None,
            on_approval=lambda _p: None,
        )
        state = self._state_with(io, timeout_s=0.01)
        with bound_session(state):
            self.assertEqual(chat._ask_permission(_shell_request()), "deny")
        self.assertEqual(state.approvals.pending_ids(), [])

    def test_a_blocking_terminal_answer_still_decides_and_is_not_timed(self) -> None:
        io = ChatIo(
            emit=lambda _m: None,
            on_assistant=lambda *_a: None,
            on_permission=lambda _request: "persist",
        )
        state = self._state_with(io, timeout_s=0.01)
        with bound_session(state):
            # Shell requests are the higher risk level, so the blocking prompt's persist is kept
            # as it was before: it is not refused by the id rule.
            self.assertEqual(chat._ask_permission(_shell_request()), "persist")

    def test_a_request_that_is_not_a_permission_request_is_denied(self) -> None:
        state = self._state_with(
            ChatIo(emit=lambda _m: None, on_assistant=lambda *_a: None)
        )
        with bound_session(state):
            self.assertEqual(chat._ask_permission(object()), "deny")


def _shell_request():
    from harness.approval import PermissionRequest

    return PermissionRequest(
        tool="shell_exec", summary="ls", persist_rules=["shell_exec(ls)"]
    )


if __name__ == "__main__":
    unittest.main()
