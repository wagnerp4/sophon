"""The route table: which request gets which answer. No sockets here, so every route is testable.

Every request must name this server's Host. API requests also need the token header. Posts need
this server's Origin and a JSON body. The client sends text, a decision, an id, or a name from a
list the engine offered; rule text, sandbox definitions and permission modes never come from it.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, BinaryIO, Protocol
from urllib.parse import unquote

from cli.serve.app_settings import AppSettings
from cli.serve.attachments import MAX_FILE_BYTES, FileGone, FileRefused
from cli.serve.controls import ChangeRefused
from cli.serve.dictation import Dictation, shared_dictation
from cli.serve.file_view import NoView
from cli.serve.last_message import CannotRepeat
from cli.serve.saved_chats import MAX_TITLE_CHARS, clean_title
from cli.serve.security import (
    TOKEN_HEADER,
    RequestRefused,
    check_json_post,
    check_post,
    host_allowed,
    read_body,
    read_json_body,
    token_matches,
)
from cli.serve.sessions import Session, SessionBusy, SessionLimit, SessionStore
from cli.serve.skill_tasks import COMMAND, NoSkill
from cli.serve.static import read_asset

MAX_MESSAGE_CHARS = 16_000
ANSWERABLE = ("once", "persist", "deny")
_SSE_PING_S = 15.0


class SwitchRefused(Exception):
    """The app stays in its project. The text says why."""


class Projects(Protocol):
    """Only the native window has this: the projects it can go to."""

    def options(self) -> dict[str, Any]: ...

    def open_recent(self, path: str, hold: Callable[[], None]) -> bool: ...

    def open_chosen(self, hold: Callable[[], None]) -> bool: ...


@dataclass(frozen=True)
class Reply:
    status: int
    body: bytes
    content_type: str = "application/json; charset=utf-8"


@dataclass(frozen=True)
class EventStream:
    """A request for the session's events after a sequence number, sent as Server-Sent Events."""

    session_id: str
    after: int
    ping_s: float = _SSE_PING_S


def json_reply(status: int, payload: Mapping[str, Any]) -> Reply:
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode(
        "utf-8"
    )
    return Reply(status, body)


class ServeApp:
    """Routes one request. Holds the token and the sessions; the transport calls handle()."""

    def __init__(
        self,
        *,
        token: str,
        port: int,
        store: SessionStore,
        on_quit: Callable[[], None] | None = None,
        on_attention: Callable[[int, bool], None] | None = None,
        projects: Projects | None = None,
        settings: AppSettings | None = None,
        dictation: Dictation | None = None,
    ) -> None:
        self.token = token
        self.port = port
        self.store = store
        # Set only by the native window (sophon-cli app): plain serve has no quit route.
        self.on_quit = on_quit
        self.on_attention = on_attention  # as above: a browser shows a message itself
        self.projects = projects
        self.settings = settings
        self.dictation = dictation or shared_dictation()

    def handle(
        self,
        method: str,
        path: str,
        query: Mapping[str, list[str]],
        headers: Mapping[str, str],
        rfile: BinaryIO,
    ) -> Reply | EventStream:
        """The answer to one request. Raises RequestRefused for every refusal."""
        if not host_allowed(headers.get("Host"), self.port):
            raise RequestRefused(403, "host not allowed")
        if not path.startswith("/api/"):
            return self._static(method, path)
        if not token_matches(self.token, headers.get(TOKEN_HEADER)):
            raise RequestRefused(401, "token missing or wrong")
        parts = [unquote(part) for part in path.split("/")[2:]]
        if parts == ["sessions"]:
            if method == "GET":
                return self._list_sessions()
            return self._create_session(method, headers, rfile)
        if parts == ["search"]:
            if method != "GET":
                raise RequestRefused(405, "method not allowed")
            return json_reply(200, self.store.search(query.get("q", [""])[0]))
        if len(parts) >= 2 and parts[0] == "sessions":
            session_id, action = parts[1], parts[2:]
            return self._session_route(
                method, session_id, action, headers, rfile, query
            )
        if parts[:1] == ["approval"] and len(parts) == 2:
            return self._approval(method, parts[1], headers, rfile)
        if parts == ["app", "quit"] and self.on_quit is not None:
            return self._quit(method, headers, rfile, self.on_quit)
        if parts == ["app", "attention"] and self.on_attention is not None:
            return self._attention(method, headers, rfile, self.on_attention)
        if parts == ["app", "project"] and self.projects is not None:
            return self._project(method, headers, rfile, self.projects)
        if parts == ["settings"] and self.settings is not None:
            return self._settings(method, headers, rfile, self.settings)
        if parts[:1] == ["dictation"]:
            return json_reply(200, self.dictation.answer(method, parts[1:], headers, rfile, self.port))
        raise RequestRefused(404, "no such route")

    def _quit(
        self,
        method: str,
        headers: Mapping[str, str],
        rfile: BinaryIO,
        on_quit: Callable[[], None],
    ) -> Reply:
        if method != "POST":
            raise RequestRefused(405, "method not allowed")
        check_json_post(headers, self.port)
        read_json_body(rfile, headers)
        on_quit()
        return json_reply(200, {"ok": True})

    def _attention(
        self,
        method: str,
        headers: Mapping[str, str],
        rfile: BinaryIO,
        show: Callable[[int, bool], None],
    ) -> Reply:
        """How many chats want the user, who is in another window; 0 when there is none any more."""
        if method != "POST":
            raise RequestRefused(405, "method not allowed")
        check_json_post(headers, self.port)
        body = read_json_body(rfile, headers)
        count, news = body.get("count"), body.get("news")
        if type(count) is not int or not 0 <= count < 1000 or not isinstance(news, bool):
            raise RequestRefused(400, "count and news are needed")
        show(count, news)
        return json_reply(200, {"ok": True})

    def _project(
        self,
        method: str,
        headers: Mapping[str, str],
        rfile: BinaryIO,
        projects: Projects,
    ) -> Reply:
        """The recent projects, or a change to one of them, or to one from the folder dialog."""
        if method == "GET":
            return json_reply(200, projects.options())
        if method != "POST":
            raise RequestRefused(405, "method not allowed")
        check_json_post(headers, self.port)
        path = read_json_body(rfile, headers).get("path")
        if path is not None and not isinstance(path, str):
            raise RequestRefused(400, "path must be text")
        if any(session.running for session in self.store.all()):
            raise RequestRefused(409, "a chat is still working; stop it first")
        end = self.store.end_all  # a chat can start to work while the dialog is open
        try:
            opening = (
                projects.open_chosen(end)
                if path is None
                else projects.open_recent(path, end)
            )
        except SwitchRefused as exc:
            raise RequestRefused(409, str(exc)) from exc
        except SessionBusy as exc:
            raise RequestRefused(
                409, "a chat is still working; stop it first"
            ) from exc
        return json_reply(200, {"opening": opening})

    def _settings(
        self, method: str, headers: Mapping[str, str], rfile: BinaryIO, settings: AppSettings
    ) -> Reply:
        """The settings of the app, or a change to one of them. A key goes in and never out."""
        said = ""
        if method == "POST":
            check_json_post(headers, self.port)
            body = read_json_body(rfile, headers)
            kind, name = body.get("kind"), body.get("name", "")
            if not isinstance(kind, str) or not isinstance(name, str) or "value" not in body:
                raise RequestRefused(400, "kind, name and value are needed")
            try:
                said = settings.change(kind, name, body["value"])
            except ChangeRefused as exc:
                raise RequestRefused(400, str(exc)) from exc
        elif method != "GET":
            raise RequestRefused(405, "method not allowed")
        return json_reply(200, {**settings.data(), "said": said})

    def _static(self, method: str, path: str) -> Reply:
        if method != "GET":
            raise RequestRefused(405, "method not allowed")
        asset = read_asset(path)
        if asset is None:
            raise RequestRefused(404, "not found")
        data, content_type = asset
        return Reply(200, data, content_type)

    def _list_sessions(self) -> Reply:
        sessions = [
            {
                "id": s.session_id,
                "title": s.title,
                "running": s.running,
                # A chat the page does not have open can still wait for an answer.
                "asking": bool(waiting := s.approvals.pending_ids()),
                "question": waiting[-1] if waiting else "",  # so that a new one is seen
                "turns": s.turns,
                "updated_at": s.updated_at,
                "open": True,
            }
            for s in self.store.all()
        ]
        sessions += [
            {
                "id": meta.id,
                "title": meta.title,
                "running": False,
                "asking": False,
                "question": "",
                "turns": meta.turns,
                "updated_at": meta.updated_at,
                "open": False,
            }
            for meta in self.store.saved()
        ]
        sessions.sort(key=lambda s: str(s["updated_at"]), reverse=True)
        return json_reply(200, {"sessions": sessions})

    def _create_session(
        self, method: str, headers: Mapping[str, str], rfile: BinaryIO
    ) -> Reply:
        if method != "POST":
            raise RequestRefused(405, "method not allowed")
        check_json_post(headers, self.port)
        body = read_json_body(rfile, headers)
        title = body.get("title", "")
        if not isinstance(title, str) or len(title) > MAX_TITLE_CHARS:
            raise RequestRefused(
                400, f"title must be text of at most {MAX_TITLE_CHARS} chars"
            )
        try:
            session = self.store.create(title)
        except SessionLimit as exc:
            raise RequestRefused(409, str(exc)) from exc
        return json_reply(201, {"id": session.session_id, "title": session.title})

    def _session_route(
        self,
        method: str,
        session_id: str,
        action: list[str],
        headers: Mapping[str, str],
        rfile: BinaryIO,
        query: Mapping[str, list[str]],
    ) -> Reply | EventStream:
        if action in (["rename"], ["delete"]):
            return self._change_session(method, session_id, action[0], headers, rfile)
        try:
            session = self.store.get(session_id)
        except SessionLimit as exc:
            raise RequestRefused(409, str(exc)) from exc
        if session is None:
            raise RequestRefused(404, "no such session")
        if action == []:
            if method != "GET":
                raise RequestRefused(405, "method not allowed")
            return json_reply(200, {"id": session.session_id, "title": session.title})
        if action == ["events"]:
            if method != "GET":
                raise RequestRefused(405, "method not allowed")
            after = _resume_point(headers, query)
            return EventStream(session.session_id, after)
        if action == ["snapshot"]:
            if method != "GET":
                raise RequestRefused(405, "method not allowed")
            return json_reply(200, session.snapshot())
        if action == ["messages"]:
            if method != "POST":
                raise RequestRefused(405, "method not allowed")
            check_json_post(headers, self.port)
            body = read_json_body(rfile, headers)
            files = body.get("files", [])
            if not isinstance(files, list) or not all(isinstance(i, str) for i in files):
                raise RequestRefused(400, "files must be a list of ids")
            text = _message_text(body, may_be_empty=bool(files))
            word = COMMAND.match(text)
            try:
                # "/name" can only be a skill here; the page does its own commands itself.
                task = session.engine.skill_task(word[1], text[word.end() :]) if word else text
                turn = session.submit(task, text if word else "", files)
            except FileRefused as exc:
                raise _refused(exc) from exc
            except NoSkill as exc:
                raise RequestRefused(400, str(exc)) from exc
            except SessionBusy as exc:
                raise RequestRefused(
                    409, "a turn is already running in this session"
                ) from exc
            return json_reply(202, {"turn": turn})
        if action == ["again"]:
            if method != "POST":
                raise RequestRefused(405, "method not allowed")
            check_json_post(headers, self.port)
            return self._again(session, read_json_body(rfile, headers))
        if action[:1] == ["files"]:
            return self._files(method, session, action[1:], headers, rfile, query)
        if action in (["review"], ["pulls"]):
            return self._review(method, session, action[0], headers, rfile, query)
        if action == ["skills"]:
            if method != "GET":
                raise RequestRefused(405, "method not allowed")
            return json_reply(200, {"skills": session.engine.skills()})
        if action == ["names"]:
            if method != "GET":
                raise RequestRefused(405, "method not allowed")
            return json_reply(200, {"names": session.engine.file_names(query.get("part", [""])[0])})
        if action == ["file"]:
            if method != "GET":
                raise RequestRefused(405, "method not allowed")
            part = query.get("part", ["1"])[0]
            line = query.get("line", ["1"])[0]
            if not all(re.fullmatch(r"[1-9][0-9]{0,8}", number) for number in (part, line)):
                raise RequestRefused(400, "part and line must be numbers from 1 on")
            wanted = int(line) if "line" in query else 0
            try:
                found = session.engine.view_file(query.get("path", [""])[0], int(part), wanted)
                return json_reply(200, found)
            except NoView as exc:
                raise RequestRefused(400, str(exc)) from exc
        if action == ["map"]:
            if method != "GET":
                raise RequestRefused(405, "method not allowed")
            return self._map(session.engine.code_map)
        if action == ["improve"]:
            if method != "GET":
                raise RequestRefused(405, "method not allowed")
            return self._map(session.engine.improve)
        if action == ["impact"]:
            if method != "GET":
                raise RequestRefused(405, "method not allowed")
            source = query.get("source", [""])[0]
            return self._map(lambda: session.engine.impact(source))
        if action == ["steps"]:
            if method != "GET":
                raise RequestRefused(405, "method not allowed")
            source = query.get("source", [""])[0]
            return self._map(lambda: session.engine.steps(source))
        if action == ["inside"]:
            if method != "GET":
                raise RequestRefused(405, "method not allowed")
            path, source = (query.get(name, [""])[0] for name in ("path", "source"))
            return self._map(lambda: session.engine.inside(path, source))
        if action == ["folders"]:
            if method != "GET":
                raise RequestRefused(405, "method not allowed")
            path, source = (query.get(name, [""])[0] for name in ("path", "source"))
            return self._map(lambda: session.engine.folders(path, source))
        if action == ["options"]:
            if method != "GET":
                raise RequestRefused(405, "method not allowed")
            return json_reply(200, session.engine.options())
        if action in (["model"], ["context"], ["reasoning"], ["access"], ["rules"]):
            if method != "POST":
                raise RequestRefused(405, "method not allowed")
            check_json_post(headers, self.port)
            body = read_json_body(rfile, headers)
            try:
                session.change(action[0], body)
            except SessionBusy as exc:
                raise RequestRefused(409, "wait for the reply, or stop it first") from exc
            except ChangeRefused as exc:
                raise RequestRefused(400, str(exc)) from exc
            return json_reply(200, {"facts": session.engine.facts()})
        if action == ["interrupt"]:
            if method != "POST":
                raise RequestRefused(405, "method not allowed")
            check_json_post(headers, self.port)
            read_json_body(rfile, headers)
            return json_reply(200, {"running": session.interrupt()})
        raise RequestRefused(404, "no such route")

    def _again(self, session: Session, body: dict[str, Any]) -> Reply:
        """Send the last message once more: "to" is the number of its record, "text" a new text."""
        number = body.get("to")
        if type(number) is not int:
            raise RequestRefused(400, "to must be the number of a message")
        text = _message_text(body) if "text" in body else None
        word = COMMAND.match(text) if text else None
        try:
            task = session.engine.skill_task(word[1], text[word.end() :]) if word and text else text
            turn = session.again(number, task, text if word and text else "")
        except (NoSkill, CannotRepeat) as exc:
            raise RequestRefused(400, str(exc)) from exc
        except SessionBusy as exc:
            raise RequestRefused(409, "a turn is already running in this session") from exc
        return json_reply(202, {"turn": turn})

    def _files(
        self,
        method: str,
        session: Session,
        action: list[str],
        headers: Mapping[str, str],
        rfile: BinaryIO,
        query: Mapping[str, list[str]],
    ) -> Reply:
        """Keep a file for the next message, or drop one again: files, files/{id}/remove."""
        if method != "POST":
            raise RequestRefused(405, "method not allowed")
        if len(action) == 2 and action[1] == "remove":
            check_json_post(headers, self.port)
            read_json_body(rfile, headers)
            session.files.remove(action[0])
            return json_reply(200, {"ok": True})
        if action:
            raise RequestRefused(404, "no such route")
        check_post(headers, self.port, "application/octet-stream")
        data = read_body(rfile, headers, cap=MAX_FILE_BYTES)
        try:
            file = session.files.add(query.get("name", [""])[0], data)
        except FileRefused as exc:
            raise _refused(exc) from exc
        except OSError as exc:
            raise RequestRefused(500, f"the file could not be kept: {exc.strerror}") from exc
        return json_reply(201, file.shown())

    def _review(
        self,
        method: str,
        session: Session,
        action: str,
        headers: Mapping[str, str],
        rfile: BinaryIO,
        query: Mapping[str, list[str]],
    ) -> Reply:
        """What changed, the open pull requests, or a turn in which the model reviews a change."""
        from integrations.git_diff import DiffError

        try:
            if method == "GET":
                if action == "pulls":
                    return json_reply(200, {"pulls": session.engine.pulls()})
                return json_reply(200, session.engine.review(query.get("source", [""])[0]))
            if method != "POST" or action != "review":
                raise RequestRefused(405, "method not allowed")
            check_json_post(headers, self.port)
            body = read_json_body(rfile, headers)
            source, focus = body.get("source"), body.get("focus", "")
            if not isinstance(source, str) or not isinstance(focus, str):
                raise RequestRefused(400, "source and focus must be text")
            if session.running:
                raise RequestRefused(409, "wait for the reply, or stop it first")
            task, shown = session.engine.review_task(source, focus)
            return json_reply(202, {"turn": session.submit(task, shown)})
        except DiffError as exc:
            raise RequestRefused(400, str(exc)) from exc
        except SessionBusy as exc:
            raise RequestRefused(409, "wait for the reply, or stop it first") from exc

    def _map(self, read: Callable[[], dict[str, Any]]) -> Reply:
        from integrations.git_diff import DiffError

        try:
            return json_reply(200, read())
        except DiffError as exc:
            raise RequestRefused(400, str(exc)) from exc

    def _change_session(
        self,
        method: str,
        session_id: str,
        action: str,
        headers: Mapping[str, str],
        rfile: BinaryIO,
    ) -> Reply:
        """Rename or delete a chat. It need not be open, and does not open for it."""
        if method != "POST":
            raise RequestRefused(405, "method not allowed")
        check_json_post(headers, self.port)
        body = read_json_body(rfile, headers)
        if action == "rename":
            title = body.get("title")
            title = clean_title(title) if isinstance(title, str) else ""
            if not title:
                raise RequestRefused(400, "title must be a non-empty text")
            done, answer = self.store.rename(session_id, title), {"title": title}
        else:
            try:
                done, answer = self.store.delete(session_id), {}
            except SessionBusy as exc:
                raise RequestRefused(409, "stop the chat before you delete it") from exc
            except OSError as exc:
                raise RequestRefused(
                    500, f"the chat could not be removed: {exc.strerror}"
                ) from exc
        if not done:
            raise RequestRefused(404, "no such session")
        return json_reply(200, {"ok": True, **answer})

    def _approval(
        self, method: str, request_id: str, headers: Mapping[str, str], rfile: BinaryIO
    ) -> Reply:
        if method != "POST":
            raise RequestRefused(405, "method not allowed")
        check_json_post(headers, self.port)
        body = read_json_body(rfile, headers)
        decision = body.get("decision")
        if decision not in ANSWERABLE:
            raise RequestRefused(400, "decision must be once, persist or deny")
        if not self.store.answer_approval(request_id, str(decision)):
            # Nothing changes: the engine keeps waiting on a live request, or has already denied.
            raise RequestRefused(
                404, "no pending approval takes that answer; nothing changed"
            )
        return json_reply(200, {"ok": True})


def _refused(exc: FileRefused) -> RequestRefused:
    return RequestRefused(410 if isinstance(exc, FileGone) else 400, str(exc))


def _message_text(body: dict[str, Any], *, may_be_empty: bool = False) -> str:
    text = body.get("text")
    if may_be_empty and text in (None, ""):
        return ""
    if not isinstance(text, str) or not text.strip():
        raise RequestRefused(400, "text must be a non-empty string")
    if len(text) > MAX_MESSAGE_CHARS:
        raise RequestRefused(
            413, f"message is longer than {MAX_MESSAGE_CHARS} characters"
        )
    return text


def _resume_point(headers: Mapping[str, str], query: Mapping[str, list[str]]) -> int:
    """The sequence number a stream resumes after: Last-Event-ID, else ?after=, else 0."""
    raw = headers.get("Last-Event-ID")
    if raw is None:
        values = query.get("after", ["0"])
        raw = values[0] if values else "0"
    if not raw.isdigit():
        raise RequestRefused(400, "the resume point must be a sequence number")
    return int(raw)
