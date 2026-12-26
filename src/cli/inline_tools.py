"""The lines a tool call makes: its verb, its subject, the output under it, and its tail.

Pure. cli.inline_model calls these for each tool.call event, so a refused call, a failed call
and a finished one each read the way the design shows them.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from cli.inline_lines import (
    TONE_ATTENTION,
    TONE_DONE,
    Line,
    format_count,
    format_elapsed,
)

VERBS: dict[str, str] = {
    "read_file": "read",
    "editor_read": "read",
    "list_files": "list",
    "write_file": "wrote",
    "editor_propose_edit": "proposed",
    "memory_propose": "proposed",
    "shell_exec": "run",
    "web_search": "search",
}
WRITE_TOOLS = frozenset({"write_file"})
_SUBJECT_KEYS = ("path", "command", "query", "file", "pattern", "url")
_SUBJECT_MAX = 60
_DETAIL_MAX_LINES = 3
_DETAIL_WIDTH = 100
_EXIT_RE = re.compile(r"exit(?: code)?[ :=]+(-?\d+)", re.IGNORECASE)
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")


def subject_of(args: Mapping[str, Any]) -> str:
    for key in _SUBJECT_KEYS:
        raw = args.get(key)
        if raw:
            text = " ".join(str(raw).split())
            return text if len(text) <= _SUBJECT_MAX else text[: _SUBJECT_MAX - 1] + "…"
    return ""


def _result_lines(result: object) -> list[str]:
    text = result.get("text", "") if isinstance(result, Mapping) else result
    lines = [" ".join(str(raw).split()) for raw in str(text or "").splitlines()]
    kept = [line[:_DETAIL_WIDTH] for line in lines if line]
    return kept


def _refusal_hint(result: str) -> tuple[str, ...]:
    """The part of a refusal a person can act on: the sandbox rule and the working alternative.

    refused_message() puts the count and the tool name first and the hint after "not run again.";
    the hint is what the line should say. Sentences become lines.
    """
    text = " ".join(result.split())
    marker = "not run again."
    if marker in text:
        text = text.split(marker, 1)[1]
    sentences = [part.strip() for part in _SENTENCE_END.split(text) if part.strip()]
    return tuple(sentence[:_DETAIL_WIDTH] for sentence in sentences)


def _exit_code(result: str) -> str:
    """'exit 1' when the output names an exit code (shell output does), else empty."""
    found = _EXIT_RE.search(result)
    return f"exit {found.group(1)}" if found else ""


def tool_line(
    name: str, args: Mapping[str, Any], status: str, latency: object, result: str
) -> Line:
    verb = VERBS.get(name, name or "tool")
    subject = subject_of(args)
    seconds = format_elapsed(float(latency)) if isinstance(latency, int | float) else ""
    details = tuple(_result_lines(result))
    if status == "refused":
        body = _refusal_hint(result)[:_DETAIL_MAX_LINES] or (
            "the sandbox stopped this call",
        )
        shown = subject if name == "shell_exec" else f"{verb} {subject}".strip()
        return Line(
            glyph="refused",
            word="refused",
            text=shown,
            tone=TONE_ATTENTION,
            details=body,
        )
    if status == "failed":
        tail = _exit_code(result)
        # The exit line is the tail; the output above it does not repeat it.
        shown = tuple(d for d in details if not (tail and _EXIT_RE.search(d)))[
            -_DETAIL_MAX_LINES:
        ]
        return Line(
            glyph="failed",
            word="failed",
            text=f"{verb} {subject}".strip(),
            meta=seconds,
            tone=TONE_ATTENTION,
            details=shown,
            tail=tail,
        )
    shown = details[-_DETAIL_MAX_LINES:] if verb == "run" else ()
    extra = ""
    if name in WRITE_TOOLS and isinstance(args.get("content"), str):
        extra = f"+{len(str(args.get('content')).splitlines())} lines"
    elif name in WRITE_TOOLS and isinstance(args.get("content_bytes"), int):
        extra = f"{format_count(args['content_bytes'])} bytes"
    return Line(
        glyph="done",
        word=verb,
        text=subject,
        meta=extra or seconds,
        tone=TONE_DONE,
        details=shown,
    )
