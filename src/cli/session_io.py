"""The UI seam of one chat session: the ChatIo a session talks through.

Each session state owns its ChatIo. A new session takes the process default, which
configure_chat_io() in cli.chat sets, so the Textual app and the REPL behave as before. While a
turn runs, its session's io is bound in a contextvar, and the module-level helpers in cli.chat
read that binding. Two sessions in one process therefore never share an io.
"""

from __future__ import annotations

import contextvars
import sys
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING

from cli.approval_registry import ApprovalRegistry, PendingApproval, process_registry

if TYPE_CHECKING:
    from cli.chat_trace import HeartbeatStep, TurnTrace
    from processing.audio.speech.session_store import SpeechClip


@dataclass(frozen=True)
class ChatIo:
    """Where a session's text, steps, prompts and choices go. Each field is one UI hook."""

    emit: Callable[[str], None]
    on_assistant: Callable[..., None]
    on_dictate: Callable[[str], None] | None = None
    on_speech_clip: Callable[[SpeechClip], None] | None = None
    on_mic: Callable[[str], None] | None = None
    on_clear: Callable[[], None] | None = None
    on_step: Callable[[HeartbeatStep], None] | None = None
    on_heartbeat_end: Callable[[], None] | None = None
    on_permission: Callable[[object], str] | None = None
    # Told of each new approval by id; it answers with ApprovalRegistry.answer(). Wins over on_permission.
    on_approval: Callable[[PendingApproval], None] | None = None
    on_setup_choice: Callable[[str], str] | None = None
    on_choice: (
        Callable[[str, list[tuple[str, str, bool]], float | None], str | None] | None
    ) = None
    on_pick_model: Callable[[str], str | None] | None = None
    on_keybinds_reload: Callable[[], None] | None = None
    on_keybinds_edit: Callable[[str], None] | None = None
    takes_commands: bool = True  # False where the user cannot type slash commands
    asks_for_edits: bool = False  # True: a proposed edit is asked about at once, not queued


def default_emit(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def default_on_assistant(text: str, trace: TurnTrace | None = None) -> None:
    if trace is not None:
        from cli.chat_display import format_turn_trace_lines

        for line in format_turn_trace_lines(trace, for_markup=False, reply_text=text):
            print(line.plain, file=sys.stderr, flush=True)
    print(text)
    print(flush=True)


def default_on_clear() -> None:
    return


def default_on_step(step: HeartbeatStep) -> None:
    from cli.chat_trace import format_heartbeat_step_plain

    print(format_heartbeat_step_plain(step), file=sys.stderr, flush=True)


def default_on_heartbeat_end() -> None:
    return


def default_on_permission(request: object) -> str:
    from harness.approval import DECISION_DENY, PermissionRequest
    from harness.prompt import prompt_stdio

    if not isinstance(request, PermissionRequest):
        return DECISION_DENY
    return prompt_stdio(request)


DEFAULT_IO = ChatIo(
    emit=default_emit,
    on_assistant=default_on_assistant,
    on_clear=default_on_clear,
    on_step=default_on_step,
    on_heartbeat_end=default_on_heartbeat_end,
    on_permission=default_on_permission,
)

_process_io: ChatIo = DEFAULT_IO


@dataclass(frozen=True)
class TurnBinding:
    """What the module-level helpers see while one session's turn runs on this thread."""

    io: ChatIo
    state: object | None = None
    approvals: ApprovalRegistry | None = None


_bound: contextvars.ContextVar[TurnBinding | None] = contextvars.ContextVar(
    "sophon_chat_turn", default=None
)


def process_io() -> ChatIo:
    """The io that a session created now takes: what configure_chat_io() last set."""
    return _process_io


def set_process_io(io: ChatIo) -> None:
    """Compatibility shim for configure_chat_io(): sets the default for sessions created later."""
    global _process_io
    _process_io = io


def reset_process_io() -> None:
    """Compatibility shim for reset_chat_io(): back to the terminal defaults."""
    global _process_io
    _process_io = DEFAULT_IO


def active_io() -> ChatIo:
    """The io of the turn running on this thread, or the process default outside a turn."""
    binding = _bound.get()
    return binding.io if binding is not None else _process_io


def active_state() -> object | None:
    """The session state of the turn running on this thread, if one is bound."""
    binding = _bound.get()
    return binding.state if binding is not None else None


def active_approvals() -> ApprovalRegistry:
    """The approval registry of the turn running on this thread, else the process registry."""
    binding = _bound.get()
    if binding is not None and binding.approvals is not None:
        return binding.approvals
    return process_registry()


def session_io(state: object) -> ChatIo:
    """The io a session owns. A state without one (a headless attempt) gets the active io."""
    owned = getattr(state, "io", None)
    return owned if isinstance(owned, ChatIo) else active_io()


@contextmanager
def bound_io(io: ChatIo) -> Iterator[ChatIo]:
    """Make io the active io on this thread until the block ends."""
    token = _bound.set(TurnBinding(io=io))
    try:
        yield io
    finally:
        _bound.reset(token)


def current_turn_cancel() -> threading.Event | None:
    """The stop event of the session whose turn runs on this thread, if it has one."""
    binding = _bound.get()
    cancel = getattr(getattr(binding, "state", None), "turn_cancel", None)
    return cancel if isinstance(cancel, threading.Event) else None


@contextmanager
def bound_session(state: object) -> Iterator[TurnBinding]:
    """Bind a session's io, state and approval registry on this thread until the block ends."""
    registry = getattr(state, "approvals", None)
    binding = TurnBinding(
        io=session_io(state),
        state=state,
        approvals=registry if isinstance(registry, ApprovalRegistry) else None,
    )
    token = _bound.set(binding)
    try:
        yield binding
    finally:
        _bound.reset(token)
