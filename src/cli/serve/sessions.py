"""The sessions the server holds: each has its engine, its event bus and approvals, one turn at a time.

The server never runs chat code itself. A session wraps an engine (cli.serve.engine for the real
chat, a scripted one in tests). The store keeps the sessions, starts a turn on its own thread, and
answers approvals for whichever session owns the request id.
"""

from __future__ import annotations

import datetime as dt
import secrets
import sys
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from cli.approval_registry import ApprovalRegistry
from cli.serve.bus import LATEST_TYPES, EventBus

MAX_SESSIONS = 8


class SessionBusy(Exception):
    """A turn is already running in this session."""


class SessionLimit(Exception):
    """The server already holds the maximum number of sessions."""


class SessionEngine(Protocol):
    """What a session needs from the engine behind it."""

    def begin_turn(self) -> None:
        """Forget an earlier stop. Called when a turn is accepted, before it can be stopped."""

    def run_turn(self, text: str) -> None:
        """Run one turn for text, blocking until it ends. Events go to the session's bus."""

    def interrupt(self) -> None:
        """Ask the running turn to stop before its next step. Returns at once."""

    def facts(self) -> dict[str, Any]:
        """Settings the session runs with: model, sandbox, network, hooks. Already redacted."""

    def close(self) -> None:
        """Release what the session holds. Called once, when the server stops."""


EngineFactory = Callable[[EventBus, ApprovalRegistry], SessionEngine]


@dataclass
class Session:
    session_id: str
    title: str
    created_at: str
    bus: EventBus
    approvals: ApprovalRegistry
    engine: SessionEngine
    turns: int = 0
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _running: bool = False

    @property
    def running(self) -> bool:
        with self._lock:
            return self._running

    def submit(self, text: str) -> int:
        """Start a turn on its own thread. Returns the turn number; raises SessionBusy if one runs."""
        with self._lock:
            if self._running:
                raise SessionBusy(self.session_id)
            self.engine.begin_turn()
            self._running = True
            self.turns += 1
            turn = self.turns
        worker = threading.Thread(
            target=self._run_turn,
            args=(text,),
            name=f"sophon-serve-{self.session_id}-turn-{turn}",
            daemon=True,
        )
        worker.start()
        return turn

    def interrupt(self) -> bool:
        """Ask the turn to stop, denying what it waits for. Returns whether a turn was running."""
        running = self.running
        self.engine.interrupt()
        for request_id in self.approvals.pending_ids():
            self.approvals.answer(request_id, "deny")
        return running

    def snapshot(self) -> dict[str, Any]:
        """Session facts, the engine's settings, and the latest usage and run-end records."""
        return {
            "session": {
                "id": self.session_id,
                "title": self.title,
                "created_at": self.created_at,
                "turns": self.turns,
                "running": self.running,
            },
            "facts": self.engine.facts(),
            "latest": {
                event_type: self.bus.latest(event_type)
                for event_type in sorted(LATEST_TYPES)
            },
            "last_seq": self.bus.last_seq,
        }

    def _run_turn(self, text: str) -> None:
        try:
            self.engine.run_turn(text)
        except Exception as exc:  # noqa: BLE001 - a turn runs on its own thread; the error is logged here
            print(
                f"(serve: turn in {self.session_id} failed: {type(exc).__name__}: {exc})",
                file=sys.stderr,
                flush=True,
            )
        finally:
            with self._lock:
                self._running = False


class SessionStore:
    """Creates, finds and closes sessions. Thread-safe; one approval timeout for every session."""

    def __init__(
        self,
        factory: EngineFactory,
        *,
        approval_timeout_s: float,
        max_sessions: int = MAX_SESSIONS,
    ) -> None:
        if approval_timeout_s <= 0:
            raise ValueError(
                "approval_timeout_s must be positive: a browser must not wait forever"
            )
        self._factory = factory
        self._timeout = approval_timeout_s
        self._max = max_sessions
        self._lock = threading.Lock()
        self._sessions: dict[str, Session] = {}

    def create(self, title: str | None = None) -> Session:
        """A new session with its own bus, approvals and engine."""
        with self._lock:
            if len(self._sessions) >= self._max:
                raise SessionLimit(f"at most {self._max} sessions")
            number = len(self._sessions) + 1
        bus = EventBus()
        approvals = ApprovalRegistry(self._timeout)
        engine = self._factory(bus, approvals)
        session = Session(
            session_id="ses_" + secrets.token_hex(6),
            title=(title or "").strip() or f"Session {number}",
            created_at=dt.datetime.now(dt.UTC).isoformat(timespec="seconds"),
            bus=bus,
            approvals=approvals,
            engine=engine,
        )
        with self._lock:
            self._sessions[session.session_id] = session
        return session

    def get(self, session_id: str) -> Session | None:
        with self._lock:
            return self._sessions.get(session_id)

    def all(self) -> list[Session]:
        with self._lock:
            return list(self._sessions.values())

    def answer_approval(self, request_id: str, decision: str) -> bool:
        """Answer a pending approval in whichever session holds it. False when none does."""
        for session in self.all():
            if session.approvals.answer(request_id, decision):
                return True
        return False

    def close(self) -> None:
        for session in self.all():
            session.bus.close()
            session.engine.close()
