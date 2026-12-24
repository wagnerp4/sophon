"""Tool calls that a model wrote into its reply text instead of a structured tool_calls field.

Local models (Nemotron, Qwen, Hermes-style chat templates) sometimes emit the call as text when
the server does not parse it. This reads the common shapes and keeps only calls to tools offered
in the request. A call that names a known tool but has bad arguments becomes a ToolCall with
parse_error set, so it is not run and the error goes back to the model (the G3 rule).
"""

from __future__ import annotations

import json
import os
import re
import uuid
from dataclasses import dataclass
from typing import Any

from backend.openai_compat import ToolCall, _arguments_object
from backend.providers import provider_spec

# <tool_call>{"name": ..., "arguments": {...}}</tool_call> (Hermes, Qwen).
_TAGGED = re.compile(r"<tool_call>(.*?)</tool_call>", re.IGNORECASE | re.DOTALL)
# <function=NAME><parameter=KEY>VALUE</parameter></function> (Qwen3-coder, Nemotron).
_FUNCTION = re.compile(
    r"<function=([^>\s]+)\s*>(.*?)</function>", re.IGNORECASE | re.DOTALL
)
_PARAMETER = re.compile(
    r"<parameter=([^>\s]+)\s*>(.*?)</parameter>", re.IGNORECASE | re.DOTALL
)
# A fenced JSON block: only counted when it is the whole reply, since a fence inside an answer
# is often an example rather than a call.
_FENCED = re.compile(r"```(?:json)?[ \t]*\n(.*?)\n?```", re.IGNORECASE | re.DOTALL)

_JSON_TYPES: dict[str, tuple[type, ...]] = {
    "string": (str,),
    "integer": (int,),
    "number": (int, float),
    "boolean": (bool,),
    "array": (list,),
    "object": (dict,),
}
_STRUCTURED_TYPES = frozenset({"integer", "number", "boolean", "array", "object"})
_ON = frozenset({"on", "1", "true", "yes"})
_OFF = frozenset({"off", "0", "false", "no"})


@dataclass(frozen=True)
class TextToolCalls:
    """The calls read from a reply, and the reply text with those call blocks removed."""

    calls: list[ToolCall]
    text: str


@dataclass(frozen=True)
class _Found:
    start: int
    end: int
    name: str
    arguments: dict[str, Any]
    parse_error: str


def _schemas(tools: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Tool name to its JSON parameter schema, for the tools offered in the request."""
    out: dict[str, dict[str, Any]] = {}
    for tool in tools:
        fn = tool.get("function") if isinstance(tool, dict) else None
        if not isinstance(fn, dict) or not isinstance(fn.get("name"), str):
            continue
        params = fn.get("parameters")
        out[fn["name"]] = params if isinstance(params, dict) else {}
    return out


def argument_problem(schema: dict[str, Any], args: dict[str, Any]) -> str:
    """Why the arguments do not fit the schema, or "" when they do."""
    for key in schema.get("required", []) or []:
        if key not in args:
            return f"missing required argument {key!r}"
    for key, value in args.items():
        declared = _declared_type(schema, key)
        accepted = _JSON_TYPES.get(declared) if declared else None
        if accepted is None:
            continue
        if isinstance(value, bool) and bool not in accepted and int in accepted:
            return f"argument {key!r} must be {declared}, not boolean"
        if not isinstance(value, accepted):
            return f"argument {key!r} must be {declared}"
    return ""


def _declared_type(schema: dict[str, Any], key: str) -> str:
    """The JSON type the schema declares for one property, or "" when it declares none."""
    props = schema.get("properties")
    prop = props.get(key) if isinstance(props, dict) else None
    declared = prop.get("type") if isinstance(prop, dict) else None
    return declared if isinstance(declared, str) else ""


def _typed_value(raw: str, declared: str) -> object:
    """A parameter's text as the value its schema asks for; text that does not convert stays text."""
    value = raw.removeprefix("\n")
    value = value.removesuffix("\n")
    if declared in _STRUCTURED_TYPES:
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            return value
    return value


def _from_function(
    match: re.Match[str], schemas: dict[str, dict[str, Any]]
) -> tuple[str, dict[str, Any]] | None:
    """The name and arguments of a <function=...> block, or None when the name is not offered."""
    name = match.group(1).strip()
    if name not in schemas:
        return None
    args: dict[str, Any] = {}
    for param in _PARAMETER.finditer(match.group(2)):
        key = param.group(1).strip()
        args[key] = _typed_value(param.group(2), _declared_type(schemas[name], key))
    return name, args


def _from_json(
    payload: object, schemas: dict[str, dict[str, Any]]
) -> tuple[str, Any] | None:
    """The name and raw arguments of a JSON call object, or None when the name is not offered."""
    if not isinstance(payload, dict):
        return None
    name = str(payload.get("name") or "").strip()
    if name not in schemas:
        return None
    raw = payload.get("arguments", payload.get("parameters"))
    return name, raw


def _found(
    span: tuple[int, int], name: str, raw_args: object, schema: dict[str, Any]
) -> _Found:
    """A call to a known tool. Arguments that are not a valid object set parse_error."""
    args, error = _arguments_object(raw_args)
    if not error:
        error = argument_problem(schema, args)
    return _Found(span[0], span[1], name, args if not error else {}, error)


def parse_text_tool_calls(
    text: str, tools: list[dict[str, Any]] | None
) -> TextToolCalls:
    """Calls written in the reply text to tools in `tools`. Text that holds no such call is
    returned unchanged, with no calls."""
    schemas = _schemas(tools or [])
    if not schemas or not text:
        return TextToolCalls([], text)
    found: list[_Found] = []
    for block in _TAGGED.finditer(text):
        body = block.group(1)
        span = (block.start(), block.end())
        if "<function=" in body.lower():
            fn = _FUNCTION.search(body)
            picked = _from_function(fn, schemas) if fn else None
            if picked is not None:
                found.append(_found(span, picked[0], picked[1], schemas[picked[0]]))
            continue
        try:
            payload = json.loads(body.strip())
        except json.JSONDecodeError:
            continue
        picked_json = _from_json(payload, schemas)
        if picked_json is not None:
            found.append(
                _found(span, picked_json[0], picked_json[1], schemas[picked_json[0]])
            )
    for block in _FUNCTION.finditer(text):
        if any(f.start <= block.start() < f.end for f in found):
            continue
        picked = _from_function(block, schemas)
        if picked is not None:
            found.append(
                _found(
                    (block.start(), block.end()),
                    picked[0],
                    picked[1],
                    schemas[picked[0]],
                )
            )
    stripped = text.strip()
    fenced = _FENCED.fullmatch(stripped)
    if not found and fenced is not None:
        try:
            payload = json.loads(fenced.group(1))
        except json.JSONDecodeError:
            payload = None
        picked_json = _from_json(payload, schemas)
        if picked_json is not None:
            span = (0, len(text))
            found.append(
                _found(span, picked_json[0], picked_json[1], schemas[picked_json[0]])
            )
    if not found:
        return TextToolCalls([], text)
    found.sort(key=lambda f: f.start)
    calls = [
        ToolCall(
            id=f"call_{uuid.uuid4().hex[:8]}",
            name=f.name,
            arguments=f.arguments,
            parse_error=f.parse_error,
            source="text",
        )
        for f in found
    ]
    pieces: list[str] = []
    pos = 0
    for f in found:
        pieces.append(text[pos : f.start])
        pos = f.end
    pieces.append(text[pos:])
    return TextToolCalls(calls, "".join(pieces).strip())


# Markers that only a tool call writes. A reply that still shows one after its calls were read
# holds a call that did not parse.
_CALL_MARKERS = (
    "<tool_call>",
    "</tool_call>",
    "<function=",
    "</function>",
    "<parameter=",
    "</parameter>",
)
_CODE_FENCE = re.compile(r"```.*?(?:```|\Z)", re.DOTALL)


def unread_call_marker(text: str, tools: list[dict[str, Any]] | None) -> str:
    """The first call marker left in a reply after its calls were read, or "" when there is none.
    Only requests that offer tools count. Fenced code is skipped: an answer that shows the call
    format is not a broken call."""
    if not tools or not text:
        return ""
    outside = _CODE_FENCE.sub("", text).lower()
    for marker in _CALL_MARKERS:
        if marker in outside:
            return marker
    return ""


def text_tool_calls_enabled(route: str) -> bool:
    """Whether a route reads tool calls from reply text. Local routes default on, cloud routes off.
    SOPHON_<ROUTE>_TEXT_TOOL_CALLS, then SOPHON_TEXT_TOOL_CALLS, override the default with on or off."""
    token = str(route or "").strip().lower()
    spec = provider_spec(token)
    enabled = bool(spec is not None and spec.is_local)
    for key in (f"SOPHON_{token.upper()}_TEXT_TOOL_CALLS", "SOPHON_TEXT_TOOL_CALLS"):
        raw = os.environ.get(key, "").strip().lower()
        if not raw:
            continue
        if raw in _ON:
            return True
        if raw in _OFF:
            return False
        raise ValueError(f"{key} must be on or off, not {raw!r}")
    return enabled
