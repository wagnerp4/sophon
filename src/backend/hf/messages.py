"""Chat messages in the shape a transformers chat template takes. No torch here."""

from __future__ import annotations

import json
import os
from typing import Any

IMAGE_TOKEN_BUDGETS = (
    70,
    140,
    280,
    560,
    1120,
)  # what Gemma 4's image processor accepts


def _call_with_mapping(call: object) -> object:
    """The tool loop keeps arguments as a JSON string, the OpenAI way. Templates want the mapping:
    Gemma 4's raises on a string, others would print it quoted."""
    if not isinstance(call, dict) or not isinstance(call.get("function"), dict):
        return call
    function = dict(call["function"])
    raw = function.get("arguments")
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw) if raw.strip() else {}
        except json.JSONDecodeError:
            parsed = {}
        function["arguments"] = parsed if isinstance(parsed, dict) else {}
    return {**call, "function": function}


def template_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Copies with tool-call arguments as mappings and attached images as content parts."""
    from processing.vision.images import hf_content

    out: list[dict[str, Any]] = []
    for message in messages:
        item = dict(message)
        if isinstance(item.get("tool_calls"), list):
            item["tool_calls"] = [
                _call_with_mapping(call) for call in item["tool_calls"]
            ]
        if "images" in item:
            item["content"] = [_decoded(part) for part in hf_content(item)]
            del item["images"]
        out.append(item)
    return out


def _decoded(part: dict[str, Any]) -> dict[str, Any]:
    """An image part as a decoded picture. Given the data URL, transformers first checks whether a
    file by that name exists, and a file planted under it would be read instead."""
    url = part.get("url") if part.get("type") == "image" else None
    if not isinstance(url, str):
        return part
    import base64
    import io

    from PIL import Image

    picture = Image.open(io.BytesIO(base64.b64decode(url.partition(",")[2])))
    picture.load()
    return {"type": "image", "image": picture}


def image_token_budget(default: int = 560) -> int:
    """Tokens one image may take, from SOPHON_IMAGE_TOKENS. More tokens read smaller text."""
    raw = os.environ.get("SOPHON_IMAGE_TOKENS", "").strip()
    return (
        int(raw)
        if raw.isascii() and raw.isdigit() and int(raw) in IMAGE_TOKEN_BUDGETS
        else default
    )


def apply_image_budget(processor: object) -> None:
    """Set the budget on a processor that has one (Gemma 4). Others are left alone."""
    image_processor = getattr(processor, "image_processor", None)
    if image_processor is not None and hasattr(image_processor, "max_soft_tokens"):
        image_processor.max_soft_tokens = image_token_budget()
