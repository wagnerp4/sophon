"""Chats on disk, so they outlive the app: one folder for each chat that has a message.

    meta.json       title, times, project and number of turns
    records.jsonl   the chat's events, added as they happen; the page draws the chat from them
    messages.json   what the model remembers, written when a turn ends

Secrets are masked in all three. The files may be damaged or changed by someone else, so reading
them never raises: what cannot be read is left out.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import shutil
import sys
import threading
from collections import deque
from collections.abc import Callable, Iterator
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from cli.host.event_log import redact_text

CHAT_ID = re.compile(r"ses_[0-9a-f]{12}")
_LOG_ID = re.compile(r"[0-9a-f]{8,64}")
MAX_TITLE_CHARS = 80
MAX_RECORDS = 4000
_MAX_FILE_BYTES = 200_000_000
_VERSION = 1
# They say how the server started, not what happened in the chat; they still name its event log.
REWIND_EVENT = "chat.rewind"  # the message with the number "to" and what followed are taken back
_NOT_KEPT = frozenset({"session.start", "session.end"})
_KEPT_KEYS = ("role", "content", "seq")  # seq: the number of the record that shows the message
_CLOSED = "Sophon closed before this ended."


def now() -> str:
    return dt.datetime.now(dt.UTC).isoformat(timespec="milliseconds")


def clean_title(text: str) -> str:
    """A title from a message or a rename: one line, no secrets, not too long."""
    line = "".join(filter(str.isprintable, " ".join(text[:2000].split())))
    return redact_text(line)[
        :MAX_TITLE_CHARS
    ].strip()  # nothing hidden splits a secret now


@dataclass
class ChatMeta:
    id: str
    title: str
    created_at: str
    updated_at: str
    project_root: str
    turns: int = 0


def _parsed(text: str) -> Any:
    """JSON that can also be sent on as UTF-8 JSON, else None."""
    try:
        value = json.loads(text)
        json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (ValueError, RecursionError):
        return None
    return value


def _read_json(path: Path) -> Any:
    try:
        if path.stat().st_size > _MAX_FILE_BYTES:
            return None
        return _parsed(path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError):
        return None


def _write_json(path: Path, value: object) -> None:
    """Replace the file in one step, so a crash leaves the old one or the new one."""
    beside = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    with open(beside, "w", encoding="utf-8", errors="replace") as file:
        json.dump(value, file, ensure_ascii=False)
    os.replace(beside, path)


def _record(value: Any, last_seq: int) -> dict[str, Any] | None:
    if not isinstance(value, dict) or not isinstance(value.get("type"), str):
        return None
    data, seq = value.get("data"), value.get("seq")
    if not isinstance(data, dict) or value["type"] in _NOT_KEPT:
        return None
    known = type(seq) is int and last_seq < seq < 2**52
    texts = {
        key: value[key] if isinstance(value.get(key), str) else None
        for key in ("ts", "session_id", "span_id", "parent_span_id")
    }
    return {
        "seq": seq if known else last_seq + 1,
        "type": value["type"],
        **texts,
        "data": data,
    }


def _taken_back(record: dict[str, Any]) -> int | None:
    """From which record on the user took the chat back, for a record that says so."""
    to = record["data"].get("to") if record["type"] == REWIND_EVENT else None
    return to if type(to) is int and to > 0 else None


def without_taken_back(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The records of an open chat that the page still shows."""
    kept: list[dict[str, Any]] = []
    for record in records:
        to = _taken_back(record)
        while to is not None and kept and kept[-1]["seq"] >= to:
            kept.pop()
        kept.append(record)
    return kept


def missing_ends(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """What the records lack when Sophon stopped in the middle of a turn: the ends of all that ran."""
    turns: dict[Any, dict] = {}
    calls: dict[Any, dict] = {}
    asked: dict[Any, dict] = {}
    told = False  # whether the turn already says how it ended
    for record in records:
        kind, span = record["type"], record["span_id"]
        if kind == "turn.start":
            told = told and bool(turns)
            turns[span] = record
        elif kind == "run.end":
            told = True
        elif kind == "turn.end":
            turns.pop(span, None)
        elif kind == "tool.start":
            calls[span] = record
        elif kind == "tool.call":
            calls.pop(span, None)
        elif kind == "approval.request":
            asked[str(record["data"].get("request_id"))] = record
        elif kind == "approval.decision":
            asked.pop(str(record["data"].get("request_id")), None)
    if not (turns or calls or asked):
        return []
    missing: list[tuple[str, dict, dict]] = []
    for request_id, record in asked.items():
        decision = {"request_id": request_id, "decision": "deny", "source": "closed"}
        missing.append(("approval.decision", record, decision))
    for record in calls.values():
        result = {**record["data"], "result": _CLOSED, "ok": False, "status": "failed"}
        missing.append(("tool.call", record, result))
    for index, record in enumerate(reversed(turns.values())):
        if index == len(turns) - 1 and not told:  # the outermost one: the user's own
            missing.append(
                ("run.end", {**record, "span_id": None}, {"status": "closed"})
            )
        missing.append(("turn.end", record, {"outcome": "closed"}))
    if (
        not turns and not told
    ):  # the turn's start is older than the records that were read
        missing.append(
            ("run.end", {**records[-1], "span_id": None}, {"status": "closed"})
        )
    seq = records[-1]["seq"]
    return [
        {**record, "seq": seq + number, "type": kind, "data": data}
        for number, (kind, record, data) in enumerate(missing, 1)
    ]


class SavedChat:
    """The files of one chat."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self._failed = False
        self._whole_lines = False
        self._lock = threading.Lock()

    def meta(self) -> ChatMeta | None:
        value = _read_json(self.folder / "meta.json")
        if not isinstance(value, dict) or value.get("version") != _VERSION:
            return None
        texts = [
            value.get(key)
            for key in ("title", "created_at", "updated_at", "project_root")
        ]
        turns = value.get("turns")
        if not all(isinstance(text, str) for text in texts) or type(turns) is not int:
            return None
        title = clean_title(texts[0]) or "Chat"
        return ChatMeta(
            self.folder.name, title, texts[1], texts[2], texts[3], max(1, turns)
        )

    def records(self, kinds: frozenset[str] = frozenset()) -> tuple[list[dict[str, Any]], bool]:
        """The newest records without those taken back, and whether older ones were left out. kinds:
        only records of these types; the others are not parsed, which takes most of the time, but
        they count, so that this reaches back as far as what the page shows."""
        marks = [f'"type":"{kind}"' for kind in (*kinds, REWIND_EVENT)] if kinds else []
        kept: deque[dict[str, Any]] = deque(maxlen=MAX_RECORDS)
        cut = False
        last_seq = 0
        try:
            with open(
                self.folder / "records.jsonl", encoding="utf-8", errors="replace"
            ) as file:
                for line in file:
                    if marks and not any(mark in line for mark in marks):
                        # Its number is not known; that of the record before will do.
                        cut = cut or len(kept) == MAX_RECORDS
                        kept.append({"seq": last_seq, "type": ""})
                        continue
                    record = _record(_parsed(line), last_seq)
                    if record is not None:
                        last_seq = record["seq"]
                        to = _taken_back(record)
                        while to is not None and kept and kept[-1]["seq"] >= to:
                            kept.pop()
                        cut = cut or len(kept) == MAX_RECORDS
                        kept.append(record)
        except OSError:
            pass  # a chat without records opens empty
        return [record for record in kept if record["type"]], cut

    def messages(self) -> list[dict[str, Any]]:
        value = _read_json(self.folder / "messages.json")
        return [
            {key: item[key] for key in _KEPT_KEYS if key in item}
            for item in (value if isinstance(value, list) else [])
            if isinstance(item, dict)
            and item.get("role") in ("user", "assistant")
            and isinstance(item.get("content"), str)
        ]

    def add(self, record: dict[str, Any]) -> None:
        """Add one record of the event log, which masked its secrets."""
        if not self.folder.is_dir():
            return  # the folder comes with the first message

        def append() -> None:
            line = json.dumps(record, ensure_ascii=False, separators=(",", ":"))
            with open(self.folder / "records.jsonl", "ab+") as file:
                if not self._whole_lines and file.tell() > 0:
                    file.seek(-1, os.SEEK_END)
                    if file.read(1) != b"\n":
                        file.write(
                            b"\n"
                        )  # a crash cut the last line; it must not take this one along
                self._whole_lines = True
                file.write(line.encode("utf-8", "replace") + b"\n")

        self._write(append)

    def save(
        self, meta: ChatMeta, messages: list[dict[str, Any]] | None = None
    ) -> bool:
        """Write the details and, when a turn has ended, what the model remembers. False on failure."""

        def write() -> None:
            self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            if messages is not None:
                texts = [
                    {
                        **{key: item[key] for key in _KEPT_KEYS if key in item},
                        "content": redact_text(item["content"]),
                    }
                    for item in messages
                    if item.get("role") != "system"
                    and isinstance(item.get("content"), str)
                ]
                _write_json(self.folder / "messages.json", texts)
            _write_json(
                self.folder / "meta.json", {"version": _VERSION, **asdict(meta)}
            )

        return self._write(write)

    def _write(self, action: Callable[[], None]) -> bool:
        """The chat goes on when it cannot be saved; the first failure is reported."""
        try:
            with self._lock:
                action()
        except (OSError, ValueError, RecursionError) as exc:
            if not self._failed:
                self._failed = True
                print(
                    f"(serve: this chat is not being saved: {exc})",
                    file=sys.stderr,
                    flush=True,
                )
            return False
        return True

    def _sources(self) -> set[str]:
        """The event logs that this chat's records came from, also those no longer shown."""
        found = set()
        try:
            with open(
                self.folder / "records.jsonl", encoding="utf-8", errors="replace"
            ) as file:
                for line in file:
                    value = _parsed(line)
                    source = value.get("session_id") if isinstance(value, dict) else ""
                    if isinstance(source, str) and _LOG_ID.fullmatch(source):
                        found.add(source)
        except OSError:
            pass
        return found

    def delete(self, logs: Path | None = None) -> None:
        """Remove the chat and, in logs, the event logs its records came from. Raises OSError."""
        for source in self._sources() if logs is not None else ():
            (logs / f"events-{source}.jsonl").unlink(missing_ok=True)
        if self.folder.is_dir():
            shutil.rmtree(self.folder)


class ChatFolder:
    """All saved chats. project() names the folder the server works in now."""

    def __init__(
        self,
        folder: Path,
        project: Callable[[], str],
        *,
        logs: Path | None = None,
        forget: Callable[[str], None] | None = None,
    ) -> None:
        """forget(chat id) removes what the memory of past chats holds of a chat."""
        self.folder = folder
        self.project = project
        self.logs = logs
        self._forget = forget

    def delete(self, chat: SavedChat) -> None:
        """Remove a chat from the memory, then its files. Raises OSError; the chat then stays."""
        if self._forget is not None:
            self._forget(chat.folder.name)
        chat.delete(self.logs)

    def chat(self, chat_id: str) -> SavedChat:
        """The files of a chat, which need not exist yet. Raises ValueError for another name."""
        if not CHAT_ID.fullmatch(chat_id):
            raise ValueError(f"not a chat id: {chat_id[:40]!r}")
        return SavedChat(self.folder / chat_id)

    def find(self, chat_id: str) -> tuple[SavedChat, ChatMeta] | None:
        """A saved chat of this project."""
        if not CHAT_ID.fullmatch(chat_id):
            return None
        chat = self.chat(chat_id)
        meta = None if chat.folder.is_symlink() else chat.meta()
        return (
            (chat, meta)
            if meta is not None and meta.project_root == self.project()
            else None
        )

    def all(self) -> Iterator[ChatMeta]:
        """The saved chats of this project, in no order."""
        try:
            names = [entry.name for entry in os.scandir(self.folder)]
        except OSError:
            return  # nothing was saved yet
        for name in names:
            found = self.find(name)
            if found is not None:
                yield found[1]


def settings_path() -> Path:
    """The file that keeps the model chosen in the app, out of reach of commands in a project."""
    return Path.home() / ".sophon" / "app-settings.json"


def forget_chat(chat_id: str, memory_db: str | None = None) -> None:
    """Remove the turns, summaries, notes and sound clips kept under a chat's id. Raises OSError."""
    import sqlite3

    from processing.text.memory.factory import open_memory_store
    from processing.text.memory.markdown_store import MarkdownMemoryStore
    from utils.device.env_bootstrap import (
        sophon_chat_audio_dir,
        sophon_memory_dir,
        sophon_project_root,
    )

    try:
        store = open_memory_store(memory_db)
        if store is not None:
            try:
                store.forget_session(chat_id)
            finally:
                store.close()
    except sqlite3.Error as exc:
        raise OSError(0, f"the memory of past chats: {exc}") from exc
    # The memory stays with the installation, whatever project a chat works in.
    notes = MarkdownMemoryStore(sophon_memory_dir(sophon_project_root()))
    notes.scratch_path(chat_id).unlink(missing_ok=True)
    clips = sophon_chat_audio_dir() / chat_id
    if clips.is_dir():
        shutil.rmtree(clips)


def default_chat_folder(memory_db: str | None = None) -> ChatFolder | None:
    """Where the app and serve keep chats, or None when SOPHON_SAVE_CHATS turns that off."""
    if os.environ.get("SOPHON_SAVE_CHATS", "1").strip().lower() in (
        "0",
        "false",
        "no",
        "off",
    ):
        return None
    from cli.host.open_project import project_root_for
    from utils.device.env_bootstrap import sophon_chat_logs_dir

    logs = sophon_chat_logs_dir()
    return ChatFolder(
        logs.with_name("chats"),
        lambda: str(project_root_for(Path.cwd())),
        logs=logs,
        forget=lambda chat_id: forget_chat(chat_id, memory_db),
    )
