"""The text of a reply while the model still writes it.

Inside live_text(callback) an adapter that can stream asks the server for a stream and hands each
new piece of answer text to the callback, and each piece of the model's thinking to a second one if
there is one. The reply it returns is the same as without a stream: the pieces are for showing, the
returned result is what counts. Adapters that cannot stream ignore the scope, and so does every
request made outside one.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

OnText = Callable[[str], None]

_on_text: ContextVar[OnText | None] = ContextVar("sophon_live_text", default=None)
_on_thinking: ContextVar[OnText | None] = ContextVar(
    "sophon_live_thinking", default=None
)


@contextmanager
def live_text(
    on_text: OnText | None, on_thinking: OnText | None = None
) -> Iterator[None]:
    """Requests made in this block stream their answer text to on_text and their thinking to
    on_thinking. Without on_text nothing streams."""
    token, thinking_token = _on_text.set(on_text), _on_thinking.set(on_thinking)
    try:
        yield
    finally:
        _on_thinking.reset(thinking_token)
        _on_text.reset(token)


def live_text_sink() -> OnText | None:
    """Where the current request streams its text, or None when nobody watches."""
    return _on_text.get()


def _ignore(piece: str) -> None:
    """Thinking that nobody watches."""


class StreamError(RuntimeError):
    """The server sent an error, or ended the stream before the reply was complete."""


def _object(line: str) -> dict[str, Any]:
    try:
        item = json.loads(line)
    except ValueError as exc:
        raise StreamError(
            f"the server sent a line that is not JSON: {line[:200]!r}"
        ) from exc
    if not isinstance(item, dict):
        raise StreamError(
            f"the server sent a line that is not an object: {line[:200]!r}"
        )
    return item


def _error_text(error: object) -> str:
    message = error.get("message") if isinstance(error, dict) else None
    return str(message or error)


def _text(content: object) -> str:
    """The text of a piece: a string, or a list of parts that hold some."""
    if isinstance(content, list):
        parts = [
            part.get("text") if isinstance(part, dict) else part for part in content
        ]
        return "".join(part for part in parts if isinstance(part, str))
    return content if isinstance(content, str) else ""


def whole_characters(text: str) -> str:
    """Text whose pieces may have cut a character in half (as UTF-16 surrogates), with the halves
    joined. A half without the other one becomes the replacement character."""
    if text.isascii():
        return text
    return text.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace")


class OllamaStream:
    """Puts Ollama's NDJSON chunks together into the object it sends without streaming."""

    def __init__(self, on_text: OnText) -> None:
        self._on_text = on_text
        self._on_thinking = _on_thinking.get() or _ignore
        self._content: list[str] = []
        self._thinking: list[str] = []
        self._calls: list[Any] = []
        self._role = ""
        self._last: dict[str, Any] | None = None

    def feed(self, raw: bytes) -> bool:
        """Take one line. True when the reply is complete and nothing more is worth waiting for."""
        line = raw.decode("utf-8", errors="replace").strip()
        if not line:
            return False
        item = _object(line)
        if item.get("error"):
            raise StreamError(_error_text(item["error"]))
        message = item.get("message")
        if isinstance(message, dict):
            self._role = str(message.get("role") or self._role)
            thinking = message.get("thinking")
            if isinstance(thinking, str) and thinking:
                self._thinking.append(thinking)
                self._on_thinking(thinking)
            if isinstance(message.get("tool_calls"), list):
                self._calls += message["tool_calls"]
            text = message.get("content")
            if isinstance(text, str) and text:
                self._content.append(text)
                self._on_text(text)
        if item.get("done"):
            self._last = item
        return self._last is not None

    def result(self) -> dict[str, Any]:
        if self._last is None:
            raise StreamError("the reply ended before it was complete")
        message: dict[str, Any] = {
            "role": self._role,
            "content": whole_characters("".join(self._content)),
        }
        if self._thinking:
            message["thinking"] = whole_characters("".join(self._thinking))
        if self._calls:
            message["tool_calls"] = self._calls
        return {**self._last, "message": message}


class OpenAiStream:
    """Puts chat.completion.chunk events together into one chat.completions response.

    A server that ignores "stream" answers with the whole response; that is passed on as it is.
    """

    _TEXT_KEYS = ("content", "refusal", "reasoning_content", "reasoning")
    _THINKING_KEYS = ("reasoning_content", "reasoning")

    def __init__(self, on_text: OnText) -> None:
        self._on_text = on_text
        self._on_thinking = _on_thinking.get() or _ignore
        self._thinking_key = ""
        self._parts: dict[str, list[str]] = {key: [] for key in self._TEXT_KEYS}
        self._calls: list[dict[str, Any]] = []
        self._finish: object = None
        self._usage: object = None
        self._done = False
        self._events = 0
        self._plain: list[str] = []

    def feed(self, raw: bytes) -> bool:
        """Take one line. True when the reply is complete and nothing more is worth waiting for."""
        line = raw.decode("utf-8", errors="replace").strip()
        if not line.startswith("data:"):
            if self._events == 0:
                self._plain.append(line)
            return False
        self._events += 1
        body = line[len("data:") :].strip()
        if body == "[DONE]":
            self._done = True
            return True
        if not body:
            return False
        item = _object(body)
        if item.get("error"):
            raise StreamError(_error_text(item["error"]))
        if isinstance(item.get("usage"), dict):
            self._usage = item["usage"]
        choices = item.get("choices")
        if isinstance(choices, list) and choices and isinstance(choices[0], dict):
            self._choice(choices[0])
        return False

    def _choice(self, choice: dict[str, Any]) -> None:
        if choice.get("finish_reason") is not None:
            self._finish = choice["finish_reason"]
        delta, message = choice.get("delta"), choice.get("message")
        if isinstance(delta, dict):
            self._pieces(delta, whole=False)
        elif isinstance(message, dict):
            self._pieces(message, whole=True)
        else:
            self._pieces({"content": choice.get("text")}, whole=False)

    def _pieces(self, source: dict[str, Any], *, whole: bool) -> None:
        """Add the texts and calls of one chunk. whole: it may repeat what came before it."""
        for key, parts in self._parts.items():
            text = _text(source.get(key))
            if whole:
                text = text.removeprefix("".join(parts))
            if text:
                parts.append(text)
                if key == "content":
                    self._on_text(text)
                elif key in self._THINKING_KEYS:
                    self._thinking_key = self._thinking_key or key
                    if key == self._thinking_key:  # some servers send it under both names
                        self._on_thinking(text)
        calls = source.get("tool_calls")
        for call in calls if isinstance(calls, list) else []:
            if isinstance(call, dict) and not (whole and self._has(call)):
                self._call(call)

    def _has(self, call: dict[str, Any]) -> bool:
        """Whether this whole call was collected already: by its id, else by name and arguments."""
        if call.get("id"):
            return any(held["id"] == str(call["id"]) for held in self._calls)
        function = call.get("function")
        function = function if isinstance(function, dict) else {}
        return any(
            held["name"] == function.get("name")
            and function.get("arguments") in (held["other"], "".join(held["arguments"]))
            for held in self._calls
        )

    def _call(self, call: dict[str, Any]) -> None:
        """One piece of a tool call: the name comes first, the arguments in pieces after it."""
        function = call.get("function")
        function = function if isinstance(function, dict) else {}
        call_id, name = str(call.get("id") or ""), str(function.get("name") or "")
        index = call.get("index") if isinstance(call.get("index"), int) else None
        held = self._continued(index, call_id, name)
        if held is None:
            held = {
                "index": index,
                "id": call_id,
                "name": "",
                "arguments": [],
                "other": None,
            }
            self._calls.append(held)
        if name and name != held["name"]:
            held["name"] += name
        arguments = function.get("arguments")
        if isinstance(arguments, str):
            held["arguments"].append(arguments)
        elif arguments is not None:
            held["other"] = (
                arguments  # an object, or a type the reader reports as an error
            )

    def _continued(
        self, index: int | None, call_id: str, name: str
    ) -> dict[str, Any] | None:
        """The call this piece goes on with, or None for a new one. In doubt it is a new one: two
        calls taken for one would run a tool with the arguments of another."""
        known = [
            held
            for held in self._calls
            if call_id
            and held["id"] == call_id
            and (index is None or held["index"] in (None, index))
        ]
        if known or (call_id and name):
            return known[0] if known else None
        same = [held for held in self._calls if index is None or held["index"] == index]
        if not same:
            return None
        begun = bool(same[-1]["arguments"]) or same[-1]["other"] is not None
        if name and (index is None or (begun and name != same[-1]["name"])):
            return None
        return same[-1]

    def result(self) -> dict[str, Any]:
        if self._events == 0:
            return _object("\n".join(self._plain))
        if self._finish is None and not self._done:
            raise StreamError("the reply ended before it was complete")
        message: dict[str, Any] = {
            key: whole_characters("".join(parts))
            for key, parts in self._parts.items()
            if parts
        }
        if self._calls:
            message["tool_calls"] = [
                {
                    "id": held["id"],
                    "type": "function",
                    "function": {
                        "name": held["name"],
                        "arguments": held["other"]
                        if held["other"] is not None
                        else whole_characters("".join(held["arguments"])),
                    },
                }
                for held in self._calls
            ]
        response: dict[str, Any] = {
            "choices": [{"message": message, "finish_reason": self._finish}]
        }
        if self._usage is not None:
            response["usage"] = self._usage
        return response
