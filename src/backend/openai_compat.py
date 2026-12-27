from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any

from backend.cancellable import read_lines, read_response
from backend.live_text import OnText, OpenAiStream, StreamError, live_text_sink


def _http_json(
    method: str,
    url: str,
    *,
    body: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    timeout_s: float = 30.0,
    on_text: OnText | None = None,
) -> Any:
    """The JSON a request answers with. With on_text the reply is a chat stream, put together here."""
    hdrs = {"User-Agent": "sophon-chat/0.1", "Accept": "application/json"}
    if headers:
        hdrs.update(headers)
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    try:
        if on_text is not None:
            stream = OpenAiStream(on_text)
            read_lines(req, timeout_s=timeout_s, on_line=stream.feed)
            return stream.result()
        raw = read_response(req, timeout_s=timeout_s).decode("utf-8", errors="replace")
    except StreamError as exc:
        raise RuntimeError(f"{url}: {exc}") from exc
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"HTTP {exc.code} on {url}: {detail}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"unreachable {url}: {exc.reason}") from exc
    if not raw.strip():
        return {}
    return json.loads(raw)


def openai_compat_base_url(env_keys: tuple[str, ...], default: str) -> str:
    for key in env_keys:
        raw = os.environ.get(key, "").strip()
        if raw:
            return raw.rstrip("/")
    return default.rstrip("/")


def list_openai_models(
    base_url: str,
    *,
    api_key: str | None = None,
    timeout_s: float = 8.0,
) -> list[str]:
    url = f"{base_url.rstrip('/')}/models"
    headers: dict[str, str] = {}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    data = _http_json("GET", url, headers=headers, timeout_s=timeout_s)
    items = data.get("data") if isinstance(data, dict) else None
    out: list[str] = []
    if isinstance(items, list):
        for item in items:
            if not isinstance(item, dict):
                continue
            mid = item.get("id")
            if isinstance(mid, str) and mid.strip():
                out.append(mid.strip())
    return sorted(set(out))


def ping_openai_compat(
    base_url: str,
    *,
    api_key: str | None = None,
    timeout_s: float = 2.0,
) -> bool:
    try:
        list_openai_models(base_url, api_key=api_key, timeout_s=timeout_s)
        return True
    except Exception:
        return False


# finish_reason values that mean the reply hit the token limit (OpenAI, Anthropic, HF).
TRUNCATED_STOP_REASONS = frozenset({"length", "max_new_tokens", "max_tokens"})


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any] = field(default_factory=dict)
    parse_error: str = ""  # set when the arguments were not a JSON object; the call must not run
    source: str = "structured"  # "structured" from the server's tool_calls, "text" read from the reply


@dataclass
class ChatCompletionResult:
    text: str
    tool_calls: list[ToolCall] = field(default_factory=list)
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    finish_reason: str | None = None
    reasoning: str | None = None
    cached_tokens: int | None = None  # prompt tokens served from the provider's cache, when reported
    cache_write_tokens: int | None = None  # prompt tokens written to the cache (Anthropic)
    # A call marker left in the reply text that no call was read from; the loop asks for it again.
    malformed_call: str = ""


def _arguments_object(raw: object) -> tuple[dict[str, Any], str]:
    """The arguments of a tool call as an object, or the reason they are not one (returns {}).
    Missing or empty arguments mean no arguments."""
    if raw is None:
        return {}, ""
    if isinstance(raw, dict):
        return raw, ""
    if not isinstance(raw, str):
        return {}, f"arguments are {type(raw).__name__}, not a JSON object"
    if not raw.strip():
        return {}, ""
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        return {}, f"invalid JSON: {exc.msg} at character {exc.pos}"
    if not isinstance(parsed, dict):
        return {}, f"arguments are {type(parsed).__name__}, not a JSON object"
    return parsed, ""


def _parse_tool_calls(message: dict[str, Any]) -> list[ToolCall]:
    raw = message.get("tool_calls")
    if not isinstance(raw, list):
        return []
    out: list[ToolCall] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        fn = item.get("function") if isinstance(item.get("function"), dict) else {}
        name = str(fn.get("name") or "").strip()
        if not name:
            continue
        args, parse_error = _arguments_object(fn.get("arguments"))
        out.append(
            ToolCall(
                id=str(item.get("id") or name),
                name=name,
                arguments=args,
                parse_error=parse_error,
            )
        )
    return out


def _content_to_text(content: object) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, dict) and isinstance(block.get("text"), str):
                parts.append(block["text"])
            elif isinstance(block, str):
                parts.append(block)
        return "".join(parts)
    return str(content)


def _message_text(message: dict[str, Any]) -> str:
    text = _content_to_text(message.get("content")).strip()
    if text:
        return text
    for key in ("refusal", "text"):
        alt = _content_to_text(message.get(key)).strip()
        if alt:
            return alt
    return ""


def _message_reasoning(message: dict[str, Any]) -> str:
    for key in ("reasoning_content", "reasoning"):
        alt = _content_to_text(message.get(key)).strip()
        if alt:
            return alt
    return ""


def _chat_response(
    url: str, body: dict[str, Any], headers: dict[str, str], timeout_s: float
) -> Any:
    """The response of a chat request, streamed when someone watches (see backend.live_text)."""
    on_text = live_text_sink()
    if on_text is not None:
        streamed = {**body, "stream": True, "stream_options": {"include_usage": True}}
        try:
            return _http_json(
                "POST", url, body=streamed, headers=headers, timeout_s=timeout_s, on_text=on_text
            )
        except RuntimeError as exc:
            # Some servers and accounts refuse streaming itself. Nothing was generated yet.
            if not re.match(r"HTTP (400|422) on \S+: .*\bstream", str(exc), re.DOTALL | re.IGNORECASE):
                raise
    return _http_json("POST", url, body=body, headers=headers, timeout_s=timeout_s)


def chat_completions(
    base_url: str,
    *,
    model: str,
    messages: list[dict[str, Any]],
    max_tokens: int,
    temperature: float | None = None,
    top_p: float | None = None,
    api_key: str | None = None,
    timeout_s: float = 600.0,
    tools: list[dict[str, Any]] | None = None,
    tool_choice: str | dict[str, Any] | None = None,
    max_token_field: str = "max_tokens",
    extra_headers: dict[str, str] | None = None,
    text_tool_calls: bool = False,
    chat_template_kwargs: dict[str, Any] | None = None,
    reasoning_effort: str = "",
) -> ChatCompletionResult:
    url = f"{base_url.rstrip('/')}/chat/completions"
    token_field = max_token_field if max_token_field in ("max_tokens", "max_completion_tokens") else "max_tokens"
    body: dict[str, Any] = {
        "model": model,
        "messages": messages,
        token_field: int(max_tokens),
        "stream": False,
    }
    if temperature is not None:
        body["temperature"] = float(temperature)
    if top_p is not None:
        body["top_p"] = float(top_p)
    if tools:
        body["tools"] = tools
        if tool_choice is not None:
            body["tool_choice"] = tool_choice
    if chat_template_kwargs:
        # Set only when a route asks for it (SOPHON_<ROUTE>_REASONING); otherwise the body is unchanged.
        body["chat_template_kwargs"] = chat_template_kwargs
    if reasoning_effort:
        body["reasoning_effort"] = reasoning_effort
    headers: dict[str, str] = {}
    if extra_headers:
        headers.update(extra_headers)
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    data = _chat_response(url, body, headers, timeout_s)
    choices = data.get("choices") if isinstance(data, dict) else None
    if not isinstance(choices, list) or not choices:
        raise RuntimeError("empty chat.completions response (no choices)")
    choice0 = choices[0] if isinstance(choices[0], dict) else {}
    message = choice0.get("message") if isinstance(choice0.get("message"), dict) else {}
    text = _message_text(message)
    if not text:
        text = _content_to_text(choice0.get("text")).strip()
    reasoning = _message_reasoning(message)
    if not reasoning:
        reasoning = _content_to_text(choice0.get("reasoning_content")).strip()
    tool_calls = _parse_tool_calls(message)
    finish = choice0.get("finish_reason")
    finish_reason = str(finish) if finish is not None else None
    malformed_call = ""
    if text_tool_calls and tools and not tool_calls and text:
        # Only when the server returned no structured call: a call written as text is read here.
        from backend.text_tool_calls import parse_text_tool_calls, unread_call_marker

        read = parse_text_tool_calls(text, tools)
        tool_calls, text = read.calls, read.text
        if not tool_calls:
            malformed_call = unread_call_marker(text, tools)
    if not text and reasoning and not tool_calls:
        text = reasoning
    if not text and not tool_calls:
        raise RuntimeError(
            f"empty assistant message (finish_reason={finish_reason!r}; no content/tool_calls)"
        )
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    cached_tokens: int | None = None
    usage = data.get("usage") if isinstance(data, dict) else None
    if isinstance(usage, dict):
        try:
            if usage.get("prompt_tokens") is not None:
                prompt_tokens = int(usage["prompt_tokens"])
            if usage.get("completion_tokens") is not None:
                completion_tokens = int(usage["completion_tokens"])
            details = usage.get("prompt_tokens_details")
            if isinstance(details, dict) and details.get("cached_tokens") is not None:
                cached_tokens = int(details["cached_tokens"])
        except (TypeError, ValueError):
            pass
    return ChatCompletionResult(
        text=text,
        tool_calls=tool_calls,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        finish_reason=finish_reason,
        reasoning=reasoning or None,
        cached_tokens=cached_tokens,
        malformed_call=malformed_call,
    )
