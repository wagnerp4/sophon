from __future__ import annotations

import json
import os
import urllib.error
import urllib.request

from backend.cancellable import read_lines, read_response
from backend.live_text import OllamaStream, StreamError, live_text_sink


def ollama_base_url() -> str:
    raw = os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434").strip()
    return raw.rstrip("/")


def ping_daemon(base_url: str | None = None, timeout_s: float = 5.0) -> None:
    base = base_url or ollama_base_url()
    url = f"{base}/api/version"
    req = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout_s):
            return
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"Ollama HTTP {exc.code} on /api/version") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Ollama unreachable at {base}: {exc.reason}") from exc


def list_model_names(base_url: str | None = None, timeout_s: float = 10.0) -> list[str]:
    base = base_url or ollama_base_url()
    url = f"{base}/api/tags"
    req = urllib.request.Request(url, method="GET")
    with urllib.request.urlopen(req, timeout=timeout_s) as resp:
        payload = json.loads(resp.read().decode())
    models = payload.get("models") or []
    out: list[str] = []
    for item in models:
        name = item.get("name")
        if isinstance(name, str) and name:
            out.append(name)
    return sorted(set(out))


def _chat_timeout_seconds(explicit: float | None) -> float:
    if explicit is not None:
        return explicit
    raw = os.environ.get("OLLAMA_CHAT_TIMEOUT_S", "").strip()
    if raw:
        return float(raw)
    return 600.0


def chat_request_timeout_seconds() -> float:
    return _chat_timeout_seconds(None)


def _show_timeout_seconds(explicit: float | None) -> float:
    if explicit is not None:
        return explicit
    raw = os.environ.get("OLLAMA_SHOW_TIMEOUT_S", "").strip()
    if raw:
        return float(raw)
    return 90.0


def verify_model_known(
    model: str,
    base_url: str | None = None,
    timeout_s: float | None = None,
) -> None:
    base = base_url or ollama_base_url()
    url = f"{base}/api/show"
    body = json.dumps({"model": model, "verbose": False}).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    deadline = _show_timeout_seconds(timeout_s)
    try:
        with urllib.request.urlopen(req, timeout=deadline) as resp:
            resp.read()
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")
        raise RuntimeError(
            f"Ollama does not expose model {model!r} (daemon at {base}). HTTP {exc.code}: {detail}"
        ) from exc
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, TimeoutError):
            raise RuntimeError(
                f"Ollama /api/show timed out after {deadline}s for {model!r}. "
                "Increase OLLAMA_SHOW_TIMEOUT_S if cloud registry resolves slowly."
            ) from exc
        raise RuntimeError(f"Ollama unreachable at {base}: {exc.reason}") from exc
    except TimeoutError as exc:
        raise RuntimeError(
            f"Ollama /api/show timed out after {deadline}s for {model!r}. "
            "Increase OLLAMA_SHOW_TIMEOUT_S if cloud registry resolves slowly."
        ) from exc


def _text_from_ollama_message(msg: object) -> str:
    content = _content_from_ollama_message(msg)
    if content:
        return content
    thinking = _thinking_from_ollama_message(msg)
    if thinking:
        return thinking
    if isinstance(msg, dict) and isinstance(msg.get("content"), str):
        return ""
    return ""


def _content_from_ollama_message(msg: object) -> str:
    if not isinstance(msg, dict):
        return ""
    content = msg.get("content")
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, dict):
                t = block.get("text")
                if isinstance(t, str):
                    parts.append(t)
            elif isinstance(block, str):
                parts.append(block)
        return "".join(parts).strip()
    return ""


def _thinking_from_ollama_message(msg: object) -> str:
    if not isinstance(msg, dict):
        return ""
    thinking = msg.get("thinking")
    if isinstance(thinking, str) and thinking.strip():
        return thinking.strip()
    return ""


def chat_complete(
    model: str,
    messages: list[dict[str, object]],
    *,
    max_new_tokens: int,
    base_url: str | None = None,
    timeout_s: float | None = None,
) -> str:
    return chat_complete_result(
        model,
        messages,
        max_new_tokens=max_new_tokens,
        base_url=base_url,
        timeout_s=timeout_s,
    ).text


def _native_tool_calls(calls: object) -> object:
    """Ollama takes a tool call's arguments as an object. The OpenAI format the tool loop keeps
    has a JSON string there, which Ollama refuses with HTTP 400 ("Value looks like object...")."""
    if not isinstance(calls, list):
        return calls
    out: list[object] = []
    for call in calls:
        function = call.get("function") if isinstance(call, dict) else None
        arguments = function.get("arguments") if isinstance(function, dict) else None
        if isinstance(arguments, str):
            try:
                parsed = json.loads(arguments) if arguments.strip() else {}
            except ValueError:
                parsed = None
            # Not an object: sent as {"value": ...}, so the request is still one Ollama accepts.
            arguments = parsed if isinstance(parsed, dict) else {"value": arguments}
            call = {**call, "function": {**function, "arguments": arguments}}
        out.append(call)
    return out


def _native_messages(messages: list[dict[str, object]]) -> list[dict[str, object]]:
    """Ollama takes a message's images as base64 strings next to its text, not as content parts,
    and tool call arguments as objects."""
    from processing.vision.images import split_data_url

    out: list[dict[str, object]] = []
    for msg in messages:
        if "tool_calls" in msg:
            msg = {**msg, "tool_calls": _native_tool_calls(msg["tool_calls"])}
        content = msg.get("content")
        if not isinstance(content, list):
            out.append(msg)
            continue
        parts = [part for part in content if isinstance(part, dict)]
        text = "".join(str(part.get("text") or "") for part in parts if part.get("type") == "text")
        urls = [part.get("image_url") for part in parts if part.get("type") == "image_url"]
        images = [split_data_url(url.get("url", "") if isinstance(url, dict) else str(url or ""))[1] for url in urls]
        item = {**msg, "content": text}
        if any(images):
            item["images"] = [data for data in images if data]
        out.append(item)
    return out


def chat_complete_result(
    model: str,
    messages: list[dict[str, object]],
    *,
    max_new_tokens: int,
    base_url: str | None = None,
    timeout_s: float | None = None,
    tools: list | None = None,
    context_tokens: int | None = None,
    reasoning: str = "",
):
    """context_tokens and reasoning: what the user chose (backend.model_tuning). Without them the
    daemon's own defaults apply."""
    from backend.openai_compat import ChatCompletionResult, ToolCall, _parse_tool_calls

    base = base_url or ollama_base_url()
    url = f"{base}/api/chat"
    on_text = live_text_sink()
    body_obj: dict[str, object] = {
        "model": model,
        "messages": _native_messages(messages),
        "stream": on_text is not None,
        "options": {"num_predict": max_new_tokens},
    }
    reloads = False
    if context_tokens:
        from backend.ollama.context_size import ensure_context, note_loaded

        reloads = ensure_context(base, model, context_tokens)
        body_obj["options"] = {"num_predict": max_new_tokens, "num_ctx": context_tokens}
    if reasoning:
        from backend.model_tuning import ollama_think

        body_obj["think"] = ollama_think(reasoning)
    if tools:
        body_obj["tools"] = tools
    body = json.dumps(body_obj).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    deadline = _chat_timeout_seconds(timeout_s)
    try:
        if on_text is None:
            data = json.loads(read_response(req, timeout_s=deadline).decode())
        else:
            stream = OllamaStream(on_text)
            read_lines(req, timeout_s=deadline, on_line=stream.feed)
            data = stream.result()
    except StreamError as exc:
        raise RuntimeError(f"Ollama: {exc}") from exc
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")
        raise RuntimeError(f"Ollama HTTP {exc.code}: {detail}") from exc
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, TimeoutError):
            raise RuntimeError(
                f"Ollama chat timed out after {deadline}s. "
                "Increase OLLAMA_CHAT_TIMEOUT_S if cloud models need longer."
            ) from exc
        raise RuntimeError(f"Ollama unreachable at {base}: {exc.reason}") from exc
    except TimeoutError as exc:
        raise RuntimeError(
            f"Ollama chat timed out after {deadline}s. "
            "Increase OLLAMA_CHAT_TIMEOUT_S if cloud models need longer."
        ) from exc
    if reloads:
        note_loaded(base, model, context_tokens)
    msg = data.get("message") or {}
    text = _content_from_ollama_message(msg)
    reasoning = _thinking_from_ollama_message(msg)
    tool_calls = _parse_ollama_tool_calls(msg, ToolCall, _parse_tool_calls)
    if not text and reasoning and not tool_calls:
        text = reasoning
    if text == "" and isinstance(msg, dict) and not tool_calls:
        if msg.get("role"):
            raise RuntimeError(f"Ollama returned no assistant text: {data!r}")
        raise RuntimeError(f"Unexpected Ollama response shape: {data!r}")
    prompt_tokens = _optional_int(data.get("prompt_eval_count"))
    completion_tokens = _optional_int(data.get("eval_count"))
    # Ollama reports a reply that hit num_predict as done_reason "length"; the loop must see it.
    if str(data.get("done_reason") or "") == "length":
        finish = "length"
    else:
        finish = "tool_calls" if tool_calls else "stop"
    return ChatCompletionResult(
        text=text,
        tool_calls=tool_calls,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        finish_reason=finish,
        reasoning=reasoning or None,
    )


def _parse_ollama_tool_calls(msg: object, tool_call_cls, parse_openai) -> list:
    if not isinstance(msg, dict):
        return []
    parsed = list(parse_openai(msg) or [])
    if parsed:
        return parsed
    raw = msg.get("tool_calls")
    if not isinstance(raw, list):
        return []
    out: list = []
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            continue
        fn = item.get("function") if isinstance(item.get("function"), dict) else item
        name = str(fn.get("name") or item.get("name") or "").strip()
        if not name:
            continue
        args_raw = fn.get("arguments", item.get("arguments"))
        args = args_raw if isinstance(args_raw, dict) else {}
        if isinstance(args_raw, str) and args_raw.strip():
            try:
                loaded = json.loads(args_raw)
                if isinstance(loaded, dict):
                    args = loaded
            except json.JSONDecodeError:
                args = {"text": args_raw}
        out.append(
            tool_call_cls(
                id=str(item.get("id") or f"ollama_{index}_{name}"),
                name=name,
                arguments=args,
            )
        )
    return out


def _optional_int(value: object) -> int | None:
    try:
        if value is None:
            return None
        return int(value)
    except (TypeError, ValueError):
        return None
