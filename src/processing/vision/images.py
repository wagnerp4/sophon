"""Images in chat messages.

A message carries the files it shows under an "images" key, next to its text:

    {"role": "user", "content": "what is wrong here?", "images": ["/abs/shot.png"]}

History, logs and memory keep seeing plain text. The content parts a backend wants are built only
on the way out, by the functions here. Stdlib only.
"""

from __future__ import annotations

import base64
import os
from pathlib import Path

IMAGE_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
}
MAX_IMAGE_BYTES = 8 * 1024 * 1024
API_BACKENDS_WITH_VISION = frozenset({"anthropic", "openai", "google"})


def image_error(path: str | Path) -> str:
    """Why this file cannot be attached, or "" when it can."""
    file = Path(path)
    if file.suffix.lower() not in IMAGE_TYPES:
        return f"{file.name}: not an image type sophon sends ({', '.join(sorted(IMAGE_TYPES))})"
    if not file.is_file():
        return f"{file}: no such file"
    if file.stat().st_size > MAX_IMAGE_BYTES:
        return f"{file.name}: larger than {MAX_IMAGE_BYTES // (1024 * 1024)} MB"
    return ""


def message_images(message: dict) -> list[str]:
    raw = message.get("images")
    return [str(item) for item in raw] if isinstance(raw, (list, tuple)) else []


def vision_enabled(
    backend_id: str, *, hf_takes_images: bool = False, override: str = "auto"
) -> bool:
    """auto: an in-process model by its type, hosted APIs yes, local servers no (they do not say)."""
    if backend_id == "hf":
        return (
            hf_takes_images and override != "off"
        )  # a text-only chat template cannot take image parts
    if override in ("on", "off"):
        return override == "on"
    return backend_id in API_BACKENDS_WITH_VISION


def image_keep() -> int:
    """How many images go out with one call. Older ones are replaced by a note."""
    raw = os.environ.get("SOPHON_IMAGE_KEEP", "").strip()
    return int(raw) if raw.isdigit() else 3


