"""Rebuild the request of one logged model call, or list the calls that were captured.

Run as `python -m cli.host.replay <events.jsonl> [span_id]` with `src/` on sys.path.
"""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from cli.host.event_log import read_events


@dataclass(frozen=True)
class ModelRequest:
    """The messages and tool definitions one model call was sent, as logged (redacted, capped)."""

    span_id: str
    provider: str
    model: str
    purpose: str
    messages: list[dict[str, Any]]
    tools: list[dict[str, Any]]


def captured_calls(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The model.request events of a log that carry a captured request, in log order."""
    return [
        event
        for event in events
        if event.get("type") == "model.request"
        and "messages_ref" in (event.get("data") or {})
    ]


def rebuild_request(events: list[dict[str, Any]], span_id: str) -> ModelRequest:
    """The request of the model call with this span id. Raises ValueError when it was not captured."""
    request = next(
        (
            e
            for e in events
            if e.get("type") == "model.request" and e.get("span_id") == span_id
        ),
        None,
    )
    if request is None:
        raise ValueError(f"no model.request with span_id {span_id!r}")
    data = request.get("data") or {}
    if "messages_ref" not in data:
        raise ValueError(
            f"model call {span_id!r} has no captured request; set SOPHON_EVENT_REQUESTS=1 to record it"
        )
    bodies = {
        event["data"]["hash"]: event["data"]["body"]
        for event in events
        if event.get("type") == "request.item"
    }
    return ModelRequest(
        span_id=span_id,
        provider=str(data.get("provider") or ""),
        model=str(data.get("model") or ""),
        purpose=str(data.get("purpose") or ""),
        messages=_resolve(data["messages_ref"], bodies, span_id),
        tools=_resolve(data.get("tools_ref") or [], bodies, span_id),
    )


def _resolve(refs: list[str], bodies: dict[str, Any], span_id: str) -> list[Any]:
    missing = [ref for ref in refs if ref not in bodies]
    if missing:
        raise ValueError(
            f"model call {span_id!r}: {len(missing)} request item(s) missing from the log"
        )
    return [bodies[ref] for ref in refs]


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] in ("-h", "--help") or len(args) > 2:
        print(
            "usage: python -m cli.host.replay <events.jsonl> [span_id]", file=sys.stderr
        )
        return 2
    events = read_events(Path(args[0]))
    if len(args) == 1:
        for event in captured_calls(events):
            data = event["data"]
            print(
                f"{event['span_id']}\t{data.get('purpose')}\t{len(data['messages_ref'])} messages"
            )
        return 0
    try:
        request = rebuild_request(events, args[1])
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(
        json.dumps(
            {
                "provider": request.provider,
                "model": request.model,
                "messages": request.messages,
                "tools": request.tools,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
