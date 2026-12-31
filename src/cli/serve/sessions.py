"""The sessions the server holds: each has its engine, its event bus and approvals, one turn at a time.

The server never runs chat code itself. A session wraps an engine (cli.serve.engine for the real
chat, a scripted one in tests). The store keeps the sessions, starts a turn on its own thread, and
answers approvals for whichever session owns the request id.
"""

from __future__ import annotations

import secrets
import sys
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import partial
from typing import TYPE_CHECKING, Any, Protocol

from cli.approval_registry import ApprovalRegistry
from cli.serve.attachments import Attachments
from cli.serve.bus import LATEST_TYPES, EventBus
from cli.serve.chat_search import Source, saved_source, search
from cli.serve.saved_chats import (
    ChatFolder,
    ChatMeta,
    SavedChat,
    clean_title,
    missing_ends,
    now,
    without_taken_back,
)

if TYPE_CHECKING:
    from cli.code_assist import FileEdit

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

    def check_again(self, number: int, *, same: bool) -> None:
        """Raise CannotRepeat unless the message with this record is the last one and can be sent
        again: as it was, or with a new text."""

    def take_back(self, number: int) -> Callable[[str | None, str], None]:
        """Take that message and its answer out of the chat. Returns what sends it again: with a new
        text and what the chat shows for it, or with None as it was."""

    def interrupt(self) -> None:
        """Ask the running turn to stop before its next step. Returns at once."""

    def facts(self) -> dict[str, Any]:
        """Settings the session runs with: model, sandbox, network, hooks. Already redacted."""

    def options(self) -> dict[str, Any]:
        """What the user can choose for this chat: models, sandboxes, and trust in AGENTS.md."""

    def change(self, kind: str, value: dict[str, Any]) -> None:
        """Make such a choice: kind is model, access or rules. Raises ChangeRefused."""

    def pending_edit(self) -> FileEdit | None:
        """The edit that the user is asked about now, for a view that shows a diff of its own."""

    def history(self) -> list[dict[str, Any]]:
        """What the model remembers of the chat, as role and content."""

    def restore(self, messages: list[dict[str, Any]]) -> None:
        """Let the model remember these messages, and no others."""

    def close(self) -> None:
        """Release what the session holds. Called once, when the session closes."""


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
    updated_at: str = ""
    named: bool = (
        False  # its title was chosen, so the first message does not become the title
    )
    chat: SavedChat | None = None  # where it is saved, when chats are
    project_root: str = ""
    opened_at: str = field(default_factory=now)
    files: Attachments = field(default_factory=Attachments, repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _running: bool = False

    @property
    def running(self) -> bool:
        with self._lock:
            return self._running

    def submit(self, text: str, shown: str = "", files: list[str] | None = None) -> int:
        """Start a turn on its own thread. Returns the turn number; raises SessionBusy if one runs.
        shown: what the chat shows for a message that Sophon wrote for the user. files: the ids of
        attached ones; raises FileRefused when one is missing."""
        self.files.check(files or [])
        with self._lock:
            if self._running:
                raise SessionBusy(self.session_id)
            self.engine.begin_turn()
            self._running = True
            self.turns += 1
            turn = self.turns
            if not self.named:
                self.title = clean_title(shown or text) or self._file_title(files) or self.title
                self.named = True
            self.updated_at = now()
        self.save()
        taken = self.files.take(files or [], self.chat.folder if self.chat else None)
        more = {name: value for name, value in (("shown", shown), ("files", taken)) if value}
        self._start(turn, lambda: self.engine.run_turn(text, **more))
        return turn

    def again(self, number: int, text: str | None, shown: str = "") -> int:
        """Send the last message, whose record has this number, once more: with a new text, or with
        None as it was. Returns the turn number; raises SessionBusy or CannotRepeat."""
        with self._lock:
            if self._running:
                raise SessionBusy(self.session_id)
            self.engine.check_again(number, same=text is None)
            before = self.bus.last_message()[1].get("text")
            if text and isinstance(before, str) and self.title == clean_title(before):
                self.title = clean_title(shown or text) or self.title  # named after its first message
            self.engine.begin_turn()
            self._running = True
            self.turns += 1
            turn = self.turns
            self.updated_at = now()

        def work() -> None:
            send = self.engine.take_back(number)
            self.save(messages=True)  # else the old answer comes back after a crash
            send(text, shown)

        self._start(turn, work)
        return turn

    def _start(self, turn: int, work: Callable[[], None]) -> None:
        worker = threading.Thread(
            target=self._run_turn,
            args=(work,),
            name=f"sophon-serve-{self.session_id}-turn-{turn}",
            daemon=True,
        )
        worker.start()

    def _file_title(self, files: list[str] | None) -> str:
        return clean_title(self.files.name(files[0])) if files else ""

    def retire(self) -> None:
        """Take no more turns. Raises SessionBusy while one runs."""
        with self._lock:
            if self._running:
                raise SessionBusy(self.session_id)
            self._running = True

    def resume(self) -> None:
        """Take turns again after retire."""
        with self._lock:
            self._running = False

    def change(self, kind: str, value: dict[str, Any]) -> None:
        """Change a setting between turns. Raises SessionBusy during one, or ChangeRefused."""
        self.retire()
        try:
            self.engine.change(kind, value)
        finally:
            self.resume()

    def rename(self, title: str) -> None:
        with self._lock:
            self.title, self.named = title, True
        self.save()

    def save(self, *, messages: bool = False) -> None:
        """Write the chat's details, and what the model remembers. An empty chat is not kept."""
        if self.chat is None or not self.turns:
            return
        meta = ChatMeta(
            self.session_id,
            self.title,
            self.created_at,
            self.updated_at,
            self.project_root,
            self.turns,
        )
        self.chat.save(meta, self.engine.history() if messages else None)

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

    def _run_turn(self, work: Callable[[], None]) -> None:
        try:
            work()
        except Exception as exc:  # noqa: BLE001 - a turn runs on its own thread; the error is logged here
            print(
                f"(serve: turn in {self.session_id} failed: {type(exc).__name__}: {exc})",
                file=sys.stderr,
                flush=True,
            )
        finally:
            self.updated_at = now()
            try:
                self.save(messages=True)
            finally:
                with self._lock:
                    self._running = False


def _records_of(bus: EventBus) -> list[dict[str, Any]]:
    return without_taken_back(bus.read_after(0)[0])


class SessionStore:
    """Creates, finds and closes sessions. Thread-safe; one approval timeout for every session.

    With chats, a session is saved and outlives the store: a saved one that is asked for opens
    again, and one that nobody uses closes when the limit is reached.
    """

    def __init__(
        self,
        factory: EngineFactory,
        *,
        approval_timeout_s: float,
        max_sessions: int = MAX_SESSIONS,
        chats: ChatFolder | None = None,
    ) -> None:
        if approval_timeout_s <= 0:
            raise ValueError(
                "approval_timeout_s must be positive: a browser must not wait forever"
            )
        self._factory = factory
        self._timeout = approval_timeout_s
        self._max = max_sessions
        self._chats = chats
        self._lock = threading.Lock()
        self._changing = (
            threading.Lock()
        )  # held while a session opens, closes or is deleted
        self._sessions: dict[str, Session] = {}
        self._count = 0
        self._ended = False

    def create(self, title: str | None = None) -> Session:
        """A new session with its own bus, approvals and engine."""
        with self._changing:
            self._make_room()
            self._count += 1
            session_id = "ses_" + secrets.token_hex(6)
            started = now()
            name = clean_title(title or "")
            meta = ChatMeta(
                session_id, name or f"Session {self._count}", started, started, "", 0
            )
            if self._chats is None:
                return self._open(meta, None, named=bool(name))
            meta.project_root = self._chats.project()
            return self._open(meta, self._chats.chat(session_id), named=bool(name))

    def _open(
        self, meta: ChatMeta, chat: SavedChat | None, *, named: bool = True
    ) -> Session:
        """Start a session, which goes on with what its chat holds."""
        records, cut = (
            chat.records() if chat is not None and meta.turns else ([], False)
        )
        for record in missing_ends(records):
            chat.add(record)
            records.append(record)
        bus = EventBus(
            restored=records,
            cut=cut,
            on_record=chat.add if chat is not None else None,
            chat_id=meta.id,
        )
        approvals = ApprovalRegistry(self._timeout)
        engine = self._factory(bus, approvals)
        if chat is not None and meta.turns:
            engine.restore(chat.messages())
        session = Session(
            session_id=meta.id,
            title=meta.title,
            created_at=meta.created_at,
            bus=bus,
            approvals=approvals,
            engine=engine,
            turns=meta.turns,
            updated_at=meta.updated_at,
            named=named,
            chat=chat,
            project_root=meta.project_root,
        )
        with self._lock:
            self._sessions[session.session_id] = session
        return session

    def _make_room(self) -> None:
        """Close the session that was idle longest when the limit is reached. Only a saved or an
        empty one, and one with files that wait for a message last: those would be lost."""
        if self._ended:
            raise SessionLimit("Sophon is closing")
        sessions = self.all()
        if len(sessions) < self._max:
            return
        for session in sorted(
            sessions, key=lambda s: (s.files.any(), max(s.updated_at, s.opened_at))
        ):
            if session.chat is None:
                continue
            try:
                session.retire()
            except SessionBusy:
                continue
            self._close(session)
            return
        raise SessionLimit(f"at most {self._max} sessions")

    def _close(self, session: Session) -> None:
        with self._lock:
            self._sessions.pop(session.session_id, None)
        session.bus.close()
        session.engine.close()
        session.files.close()

    def get(self, session_id: str) -> Session | None:
        """An open session, or a saved one, which opens."""
        with self._lock:
            session = self._sessions.get(session_id)
        if session is not None or self._chats is None:
            return session
        with self._changing:
            with self._lock:
                session = self._sessions.get(session_id)
            found = None if session is not None else self._chats.find(session_id)
            if found is None:
                return session
            self._make_room()
            return self._open(found[1], found[0])

    def saved(self) -> list[ChatMeta]:
        """The saved chats that are not open."""
        if self._chats is None:
            return []
        with self._lock:
            is_open = set(self._sessions)
        return [meta for meta in self._chats.all() if meta.id not in is_open]

    def search(self, asked: str) -> dict[str, Any]:
        """The chats of this project that have the words, the last used first."""
        found: list[tuple[str, Source]] = []
        for session in self.all():
            if session.turns:
                records = partial(_records_of, session.bus)
                found.append(
                    (session.updated_at, Source(session.session_id, session.title, records))
                )
        for meta in self.saved():
            assert self._chats is not None  # it named the chat
            found.append((meta.updated_at, saved_source(self._chats.chat(meta.id), meta)))
        found.sort(key=lambda one: one[0], reverse=True)
        return search(asked, [source for _, source in found])

    def rename(self, session_id: str, title: str) -> bool:
        """Give a chat a title. False when there is no such chat."""
        with self._changing:
            with self._lock:
                session = self._sessions.get(session_id)
            if session is not None:
                session.rename(title)
                return True
            found = self._chats.find(session_id) if self._chats is not None else None
            if found is None:
                return False
            chat, meta = found
            meta.title = title
            chat.save(meta)
            return True

    def delete(self, session_id: str) -> bool:
        """Close a chat and remove its files. False when there is no such chat; raises SessionBusy
        while it works, and OSError when the files cannot be removed."""
        with self._changing:
            with self._lock:
                session = self._sessions.get(session_id)
            found = self._chats.find(session_id) if self._chats is not None else None
            if session is not None:
                session.retire()
                session.engine.restore(
                    []
                )  # nothing of it goes into the memory of past chats
                self._close(session)
            if found is not None:
                self._chats.delete(found[0])
            elif session is not None and session.chat is not None:
                # Its details are damaged, or the app went to another project.
                self._chats.delete(session.chat)
            return session is not None or found is not None

    def end_all(self) -> None:
        """Take no more turns and no more sessions. Raises SessionBusy, and changes nothing, while a
        turn runs."""
        with self._changing:
            retired: list[Session] = []
            try:
                for session in self.all():
                    session.retire()
                    retired.append(session)
            except SessionBusy:
                for session in retired:
                    session.resume()
                raise
            self._ended = True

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
            if session.running:
                session.save(messages=True)  # the turn may not get to its end any more
            session.engine.close()
            session.files.close()
