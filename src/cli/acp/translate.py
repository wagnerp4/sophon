"""Turn the engine's event records into ACP session updates.

One translator per chat. It keeps what was already sent of the reply in progress, because ACP wants
only the new text, while the engine's live updates hold all of it.
"""

from __future__ import annotations

from typing import Any

from cli.command_text import command_text

EDIT_TOOL = "editor_propose_edit"
APPLIED = "applied:"
_KINDS = {"shell_exec": "execute", EDIT_TOOL: "edit", "write_file": "edit"}
_KINDS_BY_ENDING = {
    "read": "read",
    "ls": "read",
    "list": "read",
    "status": "read",
    "file": "read",
    "search": "search",
}
_MAX_TITLE = 200
_OVERLAP = 200

# How a run ended, when it is not simply done: the reason ACP knows, and what to tell the user.
_CONTINUE = "Send “continue” to go on."
_ENDINGS = {
    "completed": ("end_turn", ""),
    "unverified": (
        "end_turn",
        "Finished, but not verified: the checks disagree with the reply.",
    ),
    "cancelled": ("cancelled", ""),
    "closed": ("cancelled", ""),
    "truncated": ("max_tokens", f"The reply hit the output limit. {_CONTINUE}"),
    "max-rounds": (
        "max_turn_requests",
        f"The limit of tool rounds was reached. {_CONTINUE}",
    ),
    "timeout": ("end_turn", f"The time budget ran out. {_CONTINUE}"),
    "overflow": (
        "end_turn",
        "The conversation no longer fits the model's context window. Start a new chat.",
    ),
    "malformed-call": (
        "end_turn",
        f"The model sent a tool call that could not be read. {_CONTINUE}",
    ),
}


def ending(data: dict[str, Any]) -> tuple[str, str]:
    """The stop reason and the note for the user of a run.end record. An error is ("", text)."""
    status = str(data.get("status") or "completed")
    if status in _ENDINGS:
        return _ENDINGS[status]
    return "", plain(data.get("error")) or f"The run ended with: {status}."


def plain(value: Any) -> str:
    """Long texts arrive as {"text": ..., "truncated": ...}, short ones as a string."""
    text = value.get("text") if isinstance(value, dict) else value
    return text if isinstance(text, str) else ""


def text_block(text: str) -> dict[str, Any]:
    return {"type": "text", "text": text}


def text_content(text: str) -> list[dict[str, Any]]:
    """The content of a tool call that is output. The fence keeps it from being read as markdown."""
    fence = "```"
    while fence in text:
        fence += "`"
    body = f"{fence}\n{text}\n{fence}"
    return [{"type": "content", "content": text_block(body)}] if text else []


def message(kind: str, text: str, message_id: str) -> dict[str, Any]:
    return {
        "sessionUpdate": kind,
        "content": text_block(text),
        "messageId": message_id,
    }


def short_title(text: str) -> str:
    """The text on one line, with hidden characters written out."""
    first, _, rest = command_text(text.strip()).partition("\n")
    if len(first) > _MAX_TITLE or rest:
        return f"{first[: _MAX_TITLE - 1]}…"
    return first


def tool_title(name: str, args: dict[str, Any]) -> str:
    command = args.get("command")
    if name == "shell_exec" and isinstance(command, str) and command.strip():
        return short_title(command)
    label = name.replace("_", " ")
    for key in ("path", "query", "url", "description", "name"):
        value = args.get(key)
        if isinstance(value, str) and value.strip():
            return short_title(f"{label}: {value}")
    return label


def tool_kind(name: str) -> str:
    return _KINDS.get(name) or _KINDS_BY_ENDING.get(name.rpartition("_")[2], "other")


class Translator:
    """The updates of one chat, in the order of its records."""

    def __init__(self) -> None:
        self._replies: dict[Any, str] = {}
        self._thoughts: dict[Any, str] = {}
        self._tools: set[Any] = set()
        self._subagents: set[Any] = set()

    def updates(
        self, record: dict[str, Any], *, replay: bool = False
    ) -> list[dict[str, Any]]:
        """What a record, or a live update, means for the client. replay: show the user's messages
        and how runs ended too, which the client knows itself while a turn runs."""
        kind, span = record.get("type"), record.get("span_id")
        data = record.get("data")
        data = data if isinstance(data, dict) else {}
        if self._of_subagent(record) and kind not in (
            "tool.start",
            "tool.partial",
            "tool.call",
        ):
            return []
        if kind == "model.partial":
            return self._partial(span, data)
        if kind == "model.response":
            return self._reply(span, plain(data.get("text")), final=True)
        if kind == "tool.start":
            return self._tool_start(span, data)
        if kind == "tool.partial" and span in self._tools:
            content = text_content(plain(data.get("text")))
            return [_tool_update(span, content=content)] if content else []
        if kind == "tool.call":
            return self._tool_end(span, data)
        if kind == "chat.note":
            return _said(plain(data.get("text")), record)
        if kind == "context.sections":
            return _usage(data)
        if replay and kind == "message.user":
            text = plain(data.get("text"))
            return (
                [message("user_message_chunk", text, _id(span, record))] if text else []
            )
        if replay and kind == "run.end":
            stop, note = ending(data)
            return _said(note or ("Stopped." if stop == "cancelled" else ""), record)
        return []

    def _of_subagent(self, record: dict[str, Any]) -> bool:
        """A subagent has replies and turns of its own. Only its tool calls are shown."""
        kind = record.get("type")
        inside = (
            kind == "subagent.start" or record.get("parent_span_id") in self._subagents
        )
        if inside and kind in ("subagent.start", "turn.start"):
            self._subagents.add(record.get("span_id"))
        return inside

    def knows_tool(self, span: Any) -> bool:
        return span in self._tools

    def _partial(self, span: Any, data: dict[str, Any]) -> list[dict[str, Any]]:
        thinking = plain(data.get("thinking"))
        if thinking:
            new = _grown(self._thoughts.get(span, ""), thinking)
            if new:
                self._thoughts[span] = thinking
            return [message("agent_thought_chunk", new, f"{span}-t")] if new else []
        return self._reply(span, plain(data.get("text")), final=False)

    def _reply(self, span: Any, text: str, *, final: bool) -> list[dict[str, Any]]:
        text = text.lstrip()
        sent = self._replies.get(span, "")
        name = str(span)
        if text.startswith(sent):
            new = text[len(sent) :]
        elif final and text:
            # A later piece changed what was sent, for example a key that is masked now.
            new, name = text, f"{span}-full"
        else:
            new = ""
        if final:
            self._replies.pop(span, None)
            self._thoughts.pop(span, None)
        elif new:
            self._replies[span] = text
        return [message("agent_message_chunk", new, name)] if new else []

    def _tool_start(self, span: Any, data: dict[str, Any]) -> list[dict[str, Any]]:
        self._tools.add(span)
        return [_tool_call(span, data, "in_progress")]

    def _tool_end(self, span: Any, data: dict[str, Any]) -> list[dict[str, Any]]:
        result = plain(data.get("result"))
        status = "completed" if data.get("status", "done") == "done" else "failed"
        started = span in self._tools
        self._tools.discard(span)
        updates = [] if started else [_tool_call(span, data, "in_progress")]
        applied = (
            started and data.get("name") == EDIT_TOOL and result.startswith(APPLIED)
        )
        # An applied edit keeps the diff that the user agreed to.
        fields = {} if applied else {"content": text_content(result)}
        return [*updates, _tool_update(span, status=status, **fields)]


def _tool_call(span: Any, data: dict[str, Any], status: str) -> dict[str, Any]:
    name = str(data.get("name") or "tool")
    args = data.get("arguments")
    args = args if isinstance(args, dict) else {}
    return {
        "sessionUpdate": "tool_call",
        "toolCallId": str(span),
        "title": tool_title(name, args),
        "kind": tool_kind(name),
        "status": status,
        "rawInput": args,
    }


def _tool_update(span: Any, **fields: Any) -> dict[str, Any]:
    return {"sessionUpdate": "tool_call_update", "toolCallId": str(span), **fields}


def _usage(data: dict[str, Any]) -> list[dict[str, Any]]:
    used, size = data.get("total"), data.get("window")
    if type(used) is not int or type(size) is not int or used < 0 or size <= 0:
        return []
    return [{"sessionUpdate": "usage_update", "used": used, "size": size}]


def _said(text: str, record: dict[str, Any]) -> list[dict[str, Any]]:
    return (
        [message("agent_message_chunk", text, _id(record.get("span_id"), record))]
        if text
        else []
    )


def _id(span: Any, record: dict[str, Any]) -> str:
    return f"{span or 'record'}-{record.get('seq', 0)}"


def _grown(old: str, new: str) -> str:
    """What is new in a text of which only the end is kept. An update can also be a little shorter
    than the one before, because it leaves out a word that is not complete."""
    if new.startswith(old):
        return new[len(old) :]
    if old.startswith(new):
        return ""
    end = old[-_OVERLAP:]
    at = new.rfind(end)
    return new[at + len(end) :] if at >= 0 else f"\n…\n{new}"
