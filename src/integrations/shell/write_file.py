"""The task-mode write_file tool: a whole-file write the harness performs itself, under write_policy.

Off unless enabled: SOPHON_TASK_WRITE_TOOLS sets the default, and each entry point's switch
(/eval agent --write-tool, sophon-cli run --write-tool, the adapter's write_tool) overrides it.
The chat never offers this tool: its writes stay on the editor's propose and accept path.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any

from integrations.shell.refusal import Refusal
from integrations.shell.write_policy import WriteRefused, check_write

WRITE_FILE = "write_file"
TOOL_ENV = "SOPHON_TASK_WRITE_TOOLS"
MAX_BYTES_ENV = "SOPHON_TASK_WRITE_MAX_BYTES"
DEFAULT_MAX_BYTES = 256 * 1024
_TRUE = frozenset({"1", "on", "true", "yes"})

WRITE_FILE_TOOL: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": WRITE_FILE,
        "description": (
            "Write a whole file in the project folder. content is the complete new text, saved as "
            "UTF-8 with its line breaks as given. Missing folders in the project are created, and an "
            "existing file is overwritten. Use this for every file you write, instead of echo, printf, "
            "heredocs or sed -i."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "File path relative to the current folder, or absolute inside the project folder.",
                },
                "content": {
                    "type": "string",
                    "description": "The complete file content.",
                },
            },
            "required": ["path", "content"],
            "additionalProperties": False,
        },
    },
}

# The task prompt's tip when the tool is on: one line, pointing at the tool instead of heredocs.
WRITE_FILE_TIP = (
    "To write a file, call write_file with its path and the complete content: it saves UTF-8 "
    "with the line breaks as given, creates missing folders in the project, and overwrites an "
    "existing file. Do not write files with echo, printf, heredocs or sed -i."
)


def task_write_default() -> bool:
    """SOPHON_TASK_WRITE_TOOLS as a switch: 1, on, true or yes is on; anything else, or unset, is off."""
    return os.environ.get(TOOL_ENV, "").strip().lower() in _TRUE


def parse_switch(value: str) -> bool:
    """A command-line switch value: on or off."""
    token = str(value or "").strip().lower()
    if token not in ("on", "off"):
        raise ValueError(f"write-tool must be on or off, got {value!r}")
    return token == "on"


def resolve_write_tool(value: str | None) -> bool:
    """The effective switch: the command-line value when given, else the environment default."""
    return task_write_default() if value is None else parse_switch(value)


def write_max_bytes() -> int:
    """The largest content one write_file call may carry, from SOPHON_TASK_WRITE_MAX_BYTES or the default."""
    raw = os.environ.get(MAX_BYTES_ENV, "").strip()
    if not raw:
        return DEFAULT_MAX_BYTES
    if not raw.isdigit() or int(raw) < 1:
        raise ValueError(
            f"{MAX_BYTES_ENV} must be a whole number of bytes, at least 1, got {raw!r}"
        )
    return int(raw)


def task_write_tip(write_tool: bool) -> tuple[str, ...]:
    """The task prompt's write tip: the tool's line when it is on, else the heredoc tip of the shell."""
    if write_tool:
        return (WRITE_FILE_TIP,)
    from integrations.shell.tools import TASK_WRITE_TIP

    return TASK_WRITE_TIP


@dataclass(frozen=True)
class WriteOutcome:
    """One write_file call: the text the model gets, and the fields its event log entry records."""

    text: str
    path: str
    bytes_written: int
    outcome: str  # created | replaced | refused | error
    reason: str  # the refusing rule, or the error text; "" for a write

    def event_fields(self) -> dict[str, Any]:
        """The file.write event's fields: path, bytes, outcome and reason."""
        return {
            "path": self.path,
            "bytes": self.bytes_written,
            "outcome": self.outcome,
            "reason": self.reason,
        }


def execute_write_file(
    session: object, arguments: dict[str, Any], *, max_bytes: int
) -> WriteOutcome:
    """Write the file the call names, or say why not. A refusal by rule is left on session.last_refusal.

    The caller has checked the arguments against the schema. The write is in place: a new file is
    not moved over an old one, so a file the sandbox would not let a shell create is not created here.
    """
    session.last_refusal = None  # type: ignore[attr-defined]
    path = str(arguments.get("path") or "")
    content = str(arguments.get("content") or "")
    try:
        data = content.encode("utf-8")
    except UnicodeEncodeError:
        return _failed(
            path, "content is not valid UTF-8 text (it holds a lone surrogate)"
        )
    if len(data) > max_bytes:
        return _failed(
            path,
            f"content is {len(data)} bytes; the cap is {max_bytes} bytes ({MAX_BYTES_ENV})",
        )
    try:
        plan = check_write(session, path)
    except WriteRefused as exc:
        session.last_refusal = exc.refusal  # type: ignore[attr-defined]
        return _refused(path, exc.refusal, exc.reason)
    except ValueError as exc:
        return _failed(path, str(exc))
    try:
        plan.target.parent.mkdir(parents=True, exist_ok=True)
        with open(plan.target, "wb") as handle:
            handle.write(data)
    except OSError as exc:
        return _failed(path, f"could not write: {exc.strerror or type(exc).__name__}")
    shown = plan.target.relative_to(plan.workspace).as_posix()
    verb = "created" if plan.created else "replaced"
    return WriteOutcome(
        text=f"wrote {len(data)} bytes to {shown} ({verb})",
        path=path,
        bytes_written=len(data),
        outcome=verb,
        reason="",
    )


def loggable_args(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """The arguments a tool.call event may carry: a write_file's content is replaced by its size."""
    if name != WRITE_FILE:
        return arguments
    content = str(arguments.get("content") or "")
    return {
        "path": arguments.get("path"),
        "content_bytes": len(content.encode("utf-8", "replace")),
    }


def _refused(path: str, refusal: Refusal, reason: str) -> WriteOutcome:
    return WriteOutcome(
        text=f"error: write_file refused: {reason}\n{refusal.line()}",
        path=path,
        bytes_written=0,
        outcome="refused",
        reason=refusal.rule,
    )


def _failed(path: str, message: str) -> WriteOutcome:
    return WriteOutcome(
        text=f"error: write_file: {message}",
        path=path,
        bytes_written=0,
        outcome="error",
        reason=message,
    )
