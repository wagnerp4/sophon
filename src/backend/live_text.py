"""The text of a reply while the model still writes it.

Inside live_text(callback) an adapter that can stream asks the server for a stream and hands each
new piece of answer text to the callback. The reply it returns is the same as without a stream:
the pieces are for showing, the returned result is what counts. Adapters that cannot stream ignore
the scope, and so does every request made outside one.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

OnText = Callable[[str], None]

_on_text: ContextVar[OnText | None] = ContextVar("sophon_live_text", default=None)


@contextmanager
def live_text(on_text: OnText | None) -> Iterator[None]:
    """Requests made in this block stream their answer text to on_text. None changes nothing."""
    token = _on_text.set(on_text)
    try:
        yield
    finally:
        _on_text.reset(token)


def live_text_sink() -> OnText | None:
    """Where the current request streams its text, or None when nobody watches."""
    return _on_text.get()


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


class OllamaStream:
    """Puts Ollama's NDJSON chunks together into the object it sends without streaming."""

    def __init__(self, on_text: OnText) -> None:
        self._on_text = on_text
        self._content: list[str] = []
        self._thinking: list[str] = []
        self._calls: list[Any] = []
        self._role = ""
        self._last: dict[str, Any] | None = None

    def feed(self, raw: bytes) -> None:
        line = raw.decode("utf-8", errors="replace").strip()
        if not line:
            return
        item = _object(line)
        if item.get("error"):
            raise StreamError(_error_text(item["error"]))
        message = item.get("message")
        if isinstance(message, dict):
            self._role = str(message.get("role") or self._role)
            if isinstance(message.get("thinking"), str):
                self._thinking.append(message["thinking"])
            if isinstance(message.get("tool_calls"), list):
                self._calls += message["tool_calls"]
            text = message.get("content")
            if isinstance(text, str) and text:
                self._content.append(text)
                self._on_text(text)
        if item.get("done"):
            self._last = item

    def result(self) -> dict[str, Any]:
        if self._last is None:
            raise StreamError("the reply ended before it was complete")
        message: dict[str, Any] = {
            "role": self._role,
            "content": "".join(self._content),
        }
        if self._thinking:
            message["thinking"] = "".join(self._thinking)
        if self._calls:
            message["tool_calls"] = self._calls
        return {**self._last, "message": message}


class OpenAiStream:
    """Puts chat.completion.chunk events together into one chat.completions response.

    A server that ignores "stream" answers with the whole response; that is passed on as it is.
    """

    _TEXT_KEYS = ("content", "refusal", "reasoning_content", "reasoning")

    def __init__(self, on_text: OnText) -> None:
        self._on_text = on_text
        self._parts: dict[str, list[str]] = {key: [] for key in self._TEXT_KEYS}
        self._calls: dict[int, dict[str, Any]] = {}
        self._finish: object = None
        self._usage: object = None
        self._done = False
        self._events = 0
        self._plain: list[str] = []

    def feed(self, raw: bytes) -> None:
        line = raw.decode("utf-8", errors="replace").strip()
        if not line.startswith("data:"):
            if self._events == 0:
                self._plain.append(line)
            return
        self._events += 1
        body = line[len("data:") :].strip()
        if body == "[DONE]":
            self._done = True
            return
        if not body:
            return
        item = _object(body)
        if item.get("error"):
            raise StreamError(_error_text(item["error"]))
        if isinstance(item.get("usage"), dict):
            self._usage = item["usage"]
        choices = item.get("choices")
        if isinstance(choices, list) and choices and isinstance(choices[0], dict):
            self._choice(choices[0])

    def _choice(self, choice: dict[str, Any]) -> None:
        if choice.get("finish_reason") is not None:
            self._finish = choice["finish_reason"]
        delta = choice.get("delta")
        if not isinstance(delta, dict):
            return
        for key, parts in self._parts.items():
            text = delta.get(key)
            if isinstance(text, str) and text:
                parts.append(text)
                if key == "content":
                    self._on_text(text)
        calls = delta.get("tool_calls")
        for position, call in enumerate(calls if isinstance(calls, list) else []):
            if isinstance(call, dict):
                self._call(position, call)

    def _call(self, position: int, call: dict[str, Any]) -> None:
        """One piece of a tool call: the name comes first, the arguments in pieces after it."""
        index = call.get("index")
        if not isinstance(index, int):
            # No index (some servers send whole calls): a new id starts a new call.
            known = [
                i
                for i, held in self._calls.items()
                if held["id"] and held["id"] == call.get("id")
            ]
            index = (
                known[0] if known else len(self._calls) if call.get("id") else position
            )
        held = self._calls.setdefault(index, {"id": "", "name": "", "arguments": []})
        held["id"] = held["id"] or str(call.get("id") or "")
        function = call.get("function")
        if not isinstance(function, dict):
            return
        held["name"] = held["name"] or str(function.get("name") or "")
        arguments = function.get("arguments")
        if isinstance(arguments, dict):
            arguments = json.dumps(arguments, ensure_ascii=False)
        if isinstance(arguments, str):
            held["arguments"].append(arguments)

    def result(self) -> dict[str, Any]:
        if self._events == 0:
            return _object("\n".join(self._plain))
        if self._finish is None and not self._done:
            raise StreamError("the reply ended before it was complete")
        message: dict[str, Any] = {
            key: "".join(parts) for key, parts in self._parts.items() if parts
        }
        if self._calls:
            message["tool_calls"] = [
                {
                    "id": held["id"],
                    "type": "function",
                    "function": {
                        "name": held["name"],
                        "arguments": "".join(held["arguments"]),
                    },
                }
                for _index, held in sorted(self._calls.items())
            ]
        response: dict[str, Any] = {
            "choices": [{"message": message, "finish_reason": self._finish}]
        }
        if self._usage is not None:
            response["usage"] = self._usage
        return response
