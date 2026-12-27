"""The ACP agent: which request of the client does what with the chats.

One process works in one project, that of the first chat. The reading thread only sorts messages:
a stop and the user's answers count at once, other requests run in order on a second thread, and
each turn streams on its own.
"""

from __future__ import annotations

import queue
import sys
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit
from urllib.request import url2pathname

from cli.acp.approvals import decision_of, permission_request
from cli.acp.rpc import (
    INTERNAL_ERROR,
    INVALID_PARAMS,
    INVALID_REQUEST,
    METHOD_NOT_FOUND,
    NOT_FOUND,
    Connection,
    RpcError,
)
from cli.acp.translate import Translator, ending, message, plain
from cli.host.open_project import project_root_for
from cli.rules_commands import UNTRUSTED_NOTE
from cli.serve.controls import ChangeRefused
from cli.serve.sessions import Session, SessionBusy, SessionLimit, SessionStore

PROTOCOL_VERSION = 1
MAX_PROMPT_CHARS = 200_000
_POLL_S = 0.25
_LAST_REQUESTS_S = 5.0  # for what the client asked before it left
_ACCESS_NAMES = {
    "full": "Full access",
    "workspace-write": "Project only",
    "read-only": "Read only",
}
_HOW_TO_TRUST = " To trust it, open the project in the Sophon app, or run `/rules trust` in `sophon-cli chat`."


@dataclass
class _Chat:
    """A session as this client knows it."""

    session: Session
    translator: Translator = field(default_factory=Translator)
    seen: int = 0  # the last record that was sent
    live: int = 0
    quiet: set[int] = field(default_factory=set)  # records the client need not see
    chosen: dict[str, str] = field(default_factory=dict)  # its access level and model
    menus: dict[str, str] = field(default_factory=dict)  # what the client shows now


@dataclass
class _Turn:
    cancelled: bool = False
    started: bool = False


class AcpServer:
    """Answers one client. open_store gets the folder of the first chat and starts to work there."""

    def __init__(
        self,
        connection: Connection,
        open_store: Callable[[Path], SessionStore],
        *,
        version: str,
    ) -> None:
        self._connection = connection
        self._open_store = open_store
        self._version = version
        self._store: SessionStore | None = None
        self._root: Path | None = None
        self._chats: dict[str, _Chat] = {}
        self._turns: dict[str, _Turn] = {}
        self._lock = threading.Lock()  # guards _turns
        self._work: queue.SimpleQueue[Callable[[], None] | None] = queue.SimpleQueue()
        self._methods: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {
            "initialize": self._initialize,
            "session/new": self._new,
            "session/load": self._load,
            "session/set_config_option": self._set_option,
        }

    def run(self) -> None:
        """Serve until the client closes the stream."""
        worker = threading.Thread(target=self._worker, name="sophon-acp", daemon=True)
        worker.start()
        try:
            self._connection.run(self._on_request, self._on_notification)
            self._work.put(None)
            worker.join(_LAST_REQUESTS_S)
        finally:
            self.close()

    def close(self) -> None:
        """Stop the turns and save the chats."""
        for chat in list(self._chats.values()):
            if chat.session.running:
                chat.session.interrupt()
        if self._store is not None:
            self._store.close()

    # The reading thread

    def _on_request(self, message_id: Any, method: str, params: dict[str, Any]) -> None:
        if method == "session/prompt":
            self._on_prompt(message_id, params)
            return
        handler = self._methods.get(method)
        if handler is None:
            self._connection.fail(
                message_id, METHOD_NOT_FOUND, f"Sophon does not support {method}"
            )
            return
        self._work.put(lambda: self._answer(message_id, lambda: handler(params)))

    def _on_prompt(self, message_id: Any, params: dict[str, Any]) -> None:
        # Noted here, so that a stop that follows at once finds the turn.
        name, turn = str(params.get("sessionId")), _Turn()
        with self._lock:
            busy = name in self._turns
            if not busy:
                self._turns[name] = turn
        if busy:
            self._connection.fail(
                message_id, INVALID_REQUEST, "wait for the reply, or stop it first"
            )
            return
        self._work.put(lambda: self._start_turn(message_id, name, params, turn))

    def _on_notification(self, method: str, params: dict[str, Any]) -> None:
        if method != "session/cancel":
            return
        name = str(params.get("sessionId"))
        with self._lock:
            turn = self._turns.get(name)
            if turn is not None:
                turn.cancelled = True
        chat = self._chats.get(name)
        if turn is not None and chat is not None:
            chat.session.interrupt()

    # The second thread

    def _worker(self) -> None:
        while (work := self._work.get()) is not None:
            work()

    def _answer(self, message_id: Any, action: Callable[[], dict[str, Any]]) -> None:
        try:
            result = action()
        except RpcError as exc:
            self._connection.fail(message_id, exc.code, exc.message)
        except SessionLimit as exc:
            self._connection.fail(message_id, INTERNAL_ERROR, str(exc))
        except (Exception, SystemExit) as exc:  # noqa: BLE001 - one request must not end the others
            _log(f"request failed: {type(exc).__name__}: {exc}")
            text = f"Sophon could not do this: {exc or type(exc).__name__}"
            self._connection.fail(message_id, INTERNAL_ERROR, text)
        else:
            self._connection.reply(message_id, result)

    def _initialize(self, _params: dict[str, Any]) -> dict[str, Any]:
        return {
            "protocolVersion": PROTOCOL_VERSION,
            "agentInfo": {
                "name": "sophon",
                "title": "Sophon",
                "version": self._version,
            },
            "agentCapabilities": {
                "loadSession": True,
                "promptCapabilities": {
                    "image": False,
                    "audio": False,
                    "embeddedContext": True,
                },
            },
            "authMethods": [],
        }

    def _new(self, params: dict[str, Any]) -> dict[str, Any]:
        session = self._enter(params).create()
        chat = self._chats[session.session_id] = _Chat(session)
        return {"sessionId": session.session_id, "configOptions": self._options(chat)}

    def _load(self, params: dict[str, Any]) -> dict[str, Any]:
        chat = self._find_idle(self._enter(params), params)
        chat.translator = Translator()
        records, _lost = chat.session.bus.read_after(0)
        for record in records:
            for update in chat.translator.updates(record, replay=True):
                self._update(chat, update)
            chat.seen = int(record["seq"])
        return {"configOptions": self._options(chat)}

    def _set_option(self, params: dict[str, Any]) -> dict[str, Any]:
        chat = self._find_idle(self._store, params)
        kind, value = params.get("configId"), params.get("value")
        if kind not in ("model", "access") or not isinstance(value, str):
            raise RpcError(INVALID_PARAMS, "Sophon has no such option")
        before = chat.session.bus.last_seq
        try:
            chat.session.change(kind, {"name": value})
        except SessionBusy as exc:
            raise RpcError(
                INVALID_REQUEST, "wait for the reply, or stop it first"
            ) from exc
        except ChangeRefused as exc:
            raise RpcError(INVALID_PARAMS, str(exc)) from exc
        # The answer says what is chosen now, so the engine's note about it is not needed.
        chat.quiet.update(range(before + 1, chat.session.bus.last_seq + 1))
        chat.chosen[kind] = value
        return {"configOptions": self._options(chat)}

    def _find_idle(self, store: SessionStore | None, params: dict[str, Any]) -> _Chat:
        """The chat of a request that must wait until its turn was sent in full."""
        name = str(params.get("sessionId"))
        with self._lock:
            turn = self._turns.get(name)
        if turn is not None and turn.started:
            raise RpcError(INVALID_REQUEST, "wait for the reply, or stop it first")
        return self._find(store, name)

    def _enter(self, params: dict[str, Any]) -> SessionStore:
        """The chats of the project that holds cwd. It must be the one this process works in."""
        cwd = params.get("cwd")
        folder = Path(cwd) if isinstance(cwd, str) and "\0" not in cwd else None
        if folder is None or not folder.is_absolute() or not folder.is_dir():
            raise RpcError(INVALID_PARAMS, "cwd must be a folder with an absolute path")
        root = project_root_for(folder)
        if self._store is None:
            self._store, self._root = self._open_store(folder), root
        elif root != self._root:
            raise RpcError(
                INVALID_PARAMS,
                f"this Sophon works in {self._root}. Start another one for {root}.",
            )
        return self._store

    def _find(self, store: SessionStore | None, name: str) -> _Chat:
        """An open chat, or a saved one, which opens: an idle one can have closed in between."""
        session = store.get(name) if store is not None else None
        if session is None:
            raise RpcError(NOT_FOUND, "there is no such chat in this project")
        chat = self._chats.get(name)
        if chat is None or chat.session is not session:
            old = chat or _Chat(session)
            chat = _Chat(session, seen=session.bus.last_seq, menus=old.menus)
            self._choose_again(chat, old.chosen)
            self._chats[name] = chat
        return chat

    def _choose_again(self, chat: _Chat, chosen: dict[str, str]) -> None:
        """Give a chat that opened again what was chosen in it, as far as it is still on offer."""
        for kind in ("access", "model"):
            if kind not in chosen:
                continue
            try:
                chat.session.change(kind, {"name": chosen[kind]})
            except (ChangeRefused, SessionBusy):
                continue  # _check_menus tells the user
            chat.chosen[kind] = chosen[kind]
        chat.seen = chat.session.bus.last_seq

    def _check_menus(self, chat: _Chat) -> None:
        """Nothing runs with another model or access level than the client's menus show. They can
        differ when a chat opened again, or when the project's sandbox rules changed."""
        shown = chat.menus
        options = self._options(chat)
        if chat.menus == shown:
            return
        self._update(
            chat, {"sessionUpdate": "config_option_update", "configOptions": options}
        )
        raise RpcError(
            INVALID_REQUEST,
            "The model or access level of this chat is not the one that was shown. "
            "Check both menus, then send the message again.",
        )

    def _options(self, chat: _Chat) -> list[dict[str, Any]]:
        """The model and the access level for the client's menus. It must get them every time."""
        offered = chat.session.engine.options()
        models = [
            {"value": item["id"], "name": item["name"], "description": item["backend"]}
            for item in offered["models"]
            if not item.get("asks")  # a client's menu cannot ask before a chat goes to the cloud
        ]
        access = [
            {
                "value": item["name"],
                "name": _ACCESS_NAMES.get(item["name"], f"Sandbox: {item['name']}"),
                "description": "network allowed" if item["network"] else "no network",
            }
            for item in offered["access"]["profiles"]
            if item["current"] or not offered["access"]["locked"]
        ]
        menus = (
            ("model", "Model", "model", models, offered["models"], "id"),
            (
                "access",
                "Access",
                "_access",
                access,
                offered["access"]["profiles"],
                "name",
            ),
        )
        options = [
            {
                "id": menu,
                "name": name,
                "category": category,
                "type": "select",
                "currentValue": current,
                "options": choices,
            }
            for menu, name, category, choices, items, key in menus
            for current in [item[key] for item in items if item["current"]][:1]
        ]
        chat.menus = {item["id"]: item["currentValue"] for item in options}
        return options

    # A turn

    def _start_turn(
        self, message_id: Any, name: str, params: dict[str, Any], turn: _Turn
    ) -> None:
        def start() -> _Chat | None:
            chat = self._find(self._store, name)
            text = prompt_text(params.get("prompt"))
            self._check_menus(chat)
            if turn.cancelled:
                return None
            try:
                chat.session.submit(text)
            except SessionBusy as exc:
                raise RpcError(
                    INVALID_REQUEST, "wait for the reply, or stop it first"
                ) from exc
            turn.started = True
            if turn.cancelled:  # it came before the turn could be stopped
                chat.session.interrupt()
            return chat

        def finish(action: Callable[[], dict[str, Any]]) -> None:
            def ended() -> dict[str, Any]:
                try:
                    return action()
                finally:
                    with self._lock:
                        self._turns.pop(name, None)

            self._answer(message_id, ended)

        try:
            chat = start()
        except (Exception, SystemExit) as exc:  # noqa: BLE001 - finish tells the client
            failure = exc

            def fail() -> dict[str, Any]:
                raise failure

            finish(fail)
            return
        if chat is None:
            finish(lambda: {"stopReason": "cancelled"})
            return
        threading.Thread(
            target=finish,
            args=(lambda: self._stream(chat, turn),),
            name=f"sophon-acp-{name}",
            daemon=True,
        ).start()

    def _stream(self, chat: _Chat, turn: _Turn) -> dict[str, Any]:
        """Send the turn as it happens. Returns the answer to session/prompt."""
        end: dict[str, Any] | None = None
        accepted = refused = False
        while True:
            running = chat.session.running  # before reading: nothing comes after it
            records, _lost = chat.session.bus.read_after(chat.seen)
            for record in records:
                self._record(chat, record)
                chat.seen = int(record["seq"])
                if record["type"] == "message.user":
                    accepted = True
                elif record["type"] == "chat.note":
                    refused = accepted and _text(record) != UNTRUSTED_NOTE
                elif record["type"] == "turn.start":
                    accepted = refused = False
                if record["type"] == "run.end":
                    end = record.get("data") or {}
            chat.live, updates = chat.session.bus.read_live(chat.live, chat.seen)
            for update in updates:
                self._send_all(chat, update)
            if not running and not records:
                break
            chat.session.bus.wait_after(chat.seen, _POLL_S, chat.live)
        if turn.cancelled:
            return {"stopReason": "cancelled"}
        if end is None and refused:
            return {"stopReason": "end_turn"}  # by a hook; the note says why
        if end is None:
            raise RpcError(INTERNAL_ERROR, "The turn stopped on an error.")
        reason, note = ending(end)
        if not reason:
            raise RpcError(INTERNAL_ERROR, note)
        if note:
            self._update(
                chat,
                message("agent_message_chunk", f"\n\n{note}", f"end-{chat.seen}"),
            )
        return {"stopReason": reason}

    def _record(self, chat: _Chat, record: dict[str, Any]) -> None:
        if record["seq"] in chat.quiet:
            chat.quiet.discard(record["seq"])
        elif record["type"] == "approval.request":
            self._ask(chat, record)
        elif _text(record) == UNTRUSTED_NOTE:
            data = {"text": UNTRUSTED_NOTE + _HOW_TO_TRUST}
            self._send_all(chat, {**record, "data": data})
        else:
            self._send_all(chat, record)

    def _send_all(self, chat: _Chat, record: dict[str, Any]) -> None:
        for update in chat.translator.updates(record):
            self._update(chat, update)

    def _ask(self, chat: _Chat, record: dict[str, Any]) -> None:
        """Let the client ask the user. Without an answer the request times out and is denied."""
        data = record.get("data") or {}
        request_id = str(data.get("request_id"))
        parent = record.get("parent_span_id")
        call = str(parent) if chat.translator.knows_tool(parent) else request_id
        edit = chat.session.engine.pending_edit()
        shown, asked = permission_request(data, call, edit)
        kind = "tool_call_update" if call != request_id else "tool_call"
        self._update(chat, {"sessionUpdate": kind, **shown})

        def answered(result: Any) -> None:
            chat.session.approvals.answer(
                request_id, decision_of(result, asked["options"])
            )

        self._connection.request(
            "session/request_permission",
            {"sessionId": chat.session.session_id, **asked},
            answered,
        )

    def _update(self, chat: _Chat, update: dict[str, Any]) -> None:
        self._connection.notify(
            "session/update",
            {"sessionId": chat.session.session_id, "update": update},
        )


def _text(record: dict[str, Any]) -> str:
    return plain((record.get("data") or {}).get("text"))


def prompt_text(blocks: Any) -> str:
    """The user's message from its content blocks. Files are named by path, or put in as text."""
    if not isinstance(blocks, list):
        raise RpcError(INVALID_PARAMS, "prompt must be a list of content blocks")
    parts = []
    for block in blocks:
        kind = block.get("type") if isinstance(block, dict) else None
        if kind == "text" and isinstance(block.get("text"), str):
            parts.append(block["text"])
        elif kind == "resource_link" and isinstance(block.get("uri"), str):
            parts.append(f"File: {_place(block['uri'])}")
        elif kind == "resource" and isinstance(block.get("resource"), dict):
            resource = block["resource"]
            if not isinstance(resource.get("text"), str):
                raise RpcError(INVALID_PARAMS, "Sophon can read only text attachments")
            where = _place(str(resource.get("uri") or "attachment"))
            parts.append(f"File: {where}\n<file>\n{resource['text']}\n</file>")
        else:
            raise RpcError(INVALID_PARAMS, "Sophon can read only text and files here")
    text = "\n\n".join(part for part in parts if part.strip())
    text = text.encode("utf-8", "replace").decode("utf-8")  # no half characters
    if not text.strip():
        raise RpcError(INVALID_PARAMS, "the message is empty")
    if len(text) > MAX_PROMPT_CHARS:
        raise RpcError(
            INVALID_PARAMS, f"the message is longer than {MAX_PROMPT_CHARS} characters"
        )
    return text


def _place(uri: str) -> str:
    """The path of a file link; other links stay as they are."""
    try:
        parts = urlsplit(uri)
        return url2pathname(parts.path) if parts.scheme == "file" else unquote(uri)
    except (ValueError, OSError):
        return uri


def _log(text: str) -> None:
    from cli.host.event_log import redact_text

    print(f"(acp: {redact_text(text)})", file=sys.stderr, flush=True)
