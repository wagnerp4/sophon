"""The last message of a chat, which the user can send again or write anew.

The page shows a message by the number of its record. This knows which number the newest message in
the model's memory has, because a message without an answer is not kept there. A message further back
cannot be taken: what the model did since cannot be taken back.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from cli.serve.attachments import Attached


class CannotRepeat(ValueError):
    """The message cannot be sent again; the text says why."""


@dataclass
class _Sent:
    """What a message was made of, as long as the chat is open."""

    number: int
    message: dict[str, Any]
    files: list[Attached]
    waiting: list[str] = field(
        default_factory=list
    )  # images that already waited for it


def _newest(messages: list[dict[str, Any]]) -> int:
    """Where the newest message of the user is, or -1."""
    for index in range(len(messages) - 1, -1, -1):
        if messages[index].get("role") == "user":
            return index
    return -1


def _is_summary(message: dict[str, Any]) -> bool:
    from processing.text.context.compact import SUMMARY_MARK

    return str(message.get("content") or "").startswith(SUMMARY_MARK)


class LastMessage:
    """Follows the messages of one chat. state is the chat session, whose messages it takes back."""

    def __init__(self, state: Any) -> None:
        self._state = state
        # The record's number of the user's newest message in the memory: 0 for one that is older
        # than the last on the page, None when a chat of an older Sophon does not say.
        self._kept: int | None = 0
        self._sent: _Sent | None = None

    def sent(
        self,
        number: int,
        message: dict[str, Any],
        files: Sequence[Attached],
        waiting: list[str],
    ) -> None:
        """A message goes to the model now. number: of its record; 0 without one."""
        self._before = self._kept
        self._kept = number
        # A copy: a hook writes into the message itself, and would do it again.
        self._sent = _Sent(number, dict(message), list(files), waiting)

    def dropped(self) -> None:
        """It got no answer, so it is not in the memory."""
        self._kept = self._before

    def marked(self, history: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """The history to save, with the number at the message that it belongs to."""
        at = _newest(history)
        if at >= 0 and self._kept is not None:
            history[at] = {**history[at], "seq": self._kept}
        return history

    def restored(self, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """The messages of a saved chat without that number, which is kept here."""
        at = _newest(messages)
        number = messages[at].get("seq") if at >= 0 else 0
        self._kept = number if type(number) is int else None
        self._sent = None
        return [{k: v for k, v in item.items() if k != "seq"} for item in messages]

    def check(self, number: int, record: dict[str, Any], *, same: bool) -> None:
        """Raise CannotRepeat unless the message with this record can be sent again. same: as it
        was, and not with a new text."""
        if self._kept is None:
            raise CannotRepeat(
                "This chat is from an older Sophon. Send a new message; the ones after it work."
            )
        open_here = self._sent is not None and self._sent.number == number
        answered = self._kept == number
        messages = self._state.messages
        at = _newest(messages)
        if answered and (at < 0 or _is_summary(messages[at])):
            raise CannotRepeat(
                "Sophon has shortened this chat since. Send a new message."
            )
        if open_here:
            return
        # The chat was closed since. The files are not known any more, only what was read of them.
        listed = record.get("files")
        files = (
            listed if isinstance(listed, list) else []
        )  # the saved chat can be damaged
        images = any(
            isinstance(file, dict) and file.get("kind") == "image" for file in files
        )
        if (files and not same) or images:
            raise CannotRepeat(
                "Sophon was closed since and does not have the files of this message at hand."
                " Send a new message with them."
            )
        if same and not answered:
            raise CannotRepeat(
                "Sophon was closed before this was done and does not have the whole message."
                " Edit it to send it."
            )

    def take_back(self, number: int) -> tuple[dict[str, Any], list[Attached]]:
        """Take the message and what followed out of the memory. Returns it and its files."""
        state = self._state
        sent = (
            self._sent
            if self._sent is not None and self._sent.number == number
            else None
        )
        message: dict[str, Any] = {}
        if self._kept == number:
            at = _newest(state.messages)
            message = dict(state.messages[at])
            answered = any(
                item.get("role") == "assistant" for item in state.messages[at:]
            )
            del state.messages[at:]
            if (
                answered
            ):  # else that memory never got it, and an older one can have the same text
                self._forget(str(message.get("content") or ""))
            self._kept = 0
        if sent is None:
            return message, []
        pending = getattr(state, "pending_images", None)
        if pending is not None:  # a message without an answer left its images there
            mine = sent.message.get("images") or []
            pending[:] = [path for path in pending if path not in mine]
        return dict(sent.message), sent.files

    def _forget(self, content: str) -> None:
        """Take the exchange out of the memory of past chats too, or the model reads it there."""
        import sqlite3

        from cli.host.event_log import redact_text

        state = self._state
        state._last_persisted_user_obj_id = (
            0  # the next message can get the id of this one
        )
        store, scope = (
            getattr(state, "memory", None),
            getattr(state, "memory_scope", None),
        )
        if scope is None or not hasattr(store, "forget_exchange"):
            return
        try:
            # A chat that was closed since has its messages back with the secrets masked.
            store.forget_exchange(
                scope, lambda kept: kept == content or redact_text(kept) == content
            )
        except sqlite3.Error as exc:
            state.io.emit(
                f"(the old message could not be removed from the memory: {exc})"
            )

    def waiting(self, number: int) -> list[str]:
        """The images that already waited when this message was sent."""
        sent = self._sent
        return list(sent.waiting) if sent is not None and sent.number == number else []
