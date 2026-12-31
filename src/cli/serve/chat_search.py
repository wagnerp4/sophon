"""Search in the chats: their titles, what the user wrote and what the model answered.

It reads the saved records of each chat anew, newest chat first, and stops when its time is up: an
index would be one more file that holds what was said.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from cli.serve.saved_chats import ChatMeta, SavedChat

# What can be found, and what says that a reply was not the chat's own.
KINDS = frozenset(
    {"message.user", "model.response", "model.request", "turn.start", "subagent.start"}
)
MIN_CHARS = 2
MAX_CHARS = 200
MAX_CHATS = 30
MAX_SECONDS = 3.0
_BEFORE, _LENGTH = 30, 140  # characters shown before what was found, and in all


@dataclass(frozen=True)
class Source:
    """A chat to look into; records() reads those of its records that are in KINDS."""

    id: str
    title: str
    records: Callable[[], Iterable[dict[str, Any]]]


def _text(value: object) -> str:
    """Long texts are kept as {"text", "truncated"}, short ones as they are."""
    text = value.get("text") if isinstance(value, dict) else value
    return text if isinstance(text, str) else ""


def said(records: Iterable[dict[str, Any]]) -> Iterable[tuple[int, str, str]]:
    """The number, the speaker and the text of each message that the chat shows."""
    inner: set[Any] = set()  # requests that did not answer the user, such as a summary
    subagents: set[Any] = set()
    for record in records:
        kind, data = record["type"], record["data"]
        span, parent = record.get("span_id"), record.get("parent_span_id")
        if kind == "message.user":
            yield record["seq"], "you", _text(data.get("text"))
        elif kind == "subagent.start" or (parent is not None and parent in subagents):
            if kind in ("subagent.start", "turn.start"):
                subagents.add(span)
        elif kind == "model.request" and data.get("purpose") not in (None, "", "chat"):
            inner.add(span)
        elif kind == "model.response" and span not in inner:
            yield record["seq"], "sophon", _text(data.get("text"))


def _piece(text: str, found: re.Match[str]) -> str:
    """One line around what was found."""
    start = max(0, found.start() - _BEFORE)
    line = " ".join(text[start : start + _LENGTH].split())
    line = "".join(filter(str.isprintable, line))  # it can also go to a terminal
    return f"{'…' if start else ''}{line}{'…' if start + _LENGTH < len(text) else ''}"


def _place(words: list[re.Pattern[str]], text: str) -> re.Match[str] | None:
    """The first place of one of the words in a text that has them all."""
    first = None
    for word in words:
        place = word.search(text)
        if place is None:
            return None
        if first is None or place.start() < first.start():
            first = place
    return first


def saved_source(chat: SavedChat, meta: ChatMeta) -> Source:
    """A chat that is not open."""
    return Source(meta.id, meta.title, lambda: chat.records(KINDS)[0])


def search(asked: str, sources: Iterable[Source]) -> dict[str, Any]:
    """The chats with a message, or a title, that has all the words. For each the newest message
    that has them, and how many do. cut: there was not enough time or room for all."""
    words = [
        re.compile(re.escape(word), re.IGNORECASE) for word in asked[:MAX_CHARS].split()
    ]
    chats: list[dict[str, Any]] = []
    if not words or len(asked.strip()) < MIN_CHARS:
        return {"chats": chats, "cut": False}
    end = time.monotonic() + MAX_SECONDS
    for source in sources:
        if len(chats) == MAX_CHATS or time.monotonic() > end:
            return {"chats": chats, "cut": True}
        count, newest, late = 0, None, False
        for number, who, text in reversed(list(said(source.records()))):
            late = time.monotonic() > end
            if late:
                break
            place = _place(words, text)
            if place is not None:
                count += 1
                newest = newest or (number, who, text, place)
        if late and newest is None:
            return {"chats": chats, "cut": True}
        if newest is None and not all(word.search(source.title) for word in words):
            continue
        message = None
        if newest is not None:
            number, who, text, place = newest
            message = {"seq": number, "who": who, "text": _piece(text, place)}
        chats.append(
            {"id": source.id, "title": source.title, "count": count, "message": message}
        )
        if late:
            return {"chats": chats, "cut": True}
    return {"chats": chats, "cut": False}
