"""Images in chat messages.

A message carries the files it shows under an "images" key, next to its text:

    {"role": "user", "content": "what is wrong here?", "images": ["/abs/shot.png"]}

History, logs and memory keep seeing plain text. The content parts a backend wants are built only
on the way out, by the functions here. Stdlib only.
"""

from __future__ import annotations

import base64
import os
import shlex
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


def attachments(text: str, root: str | Path) -> tuple[list[str], list[str]]:
    """The files named after /image and the reasons others were refused. The text is one path that
    may hold spaces or quotes, or several paths in shell quoting. Relative ones start at root.

    Never raises: a path the system cannot look at (unknown ~user, too long, no permission) or an
    unbalanced quote is a refusal, not an end to the session.
    """

    def place(word: str) -> Path:
        path = Path(word).expanduser()
        return path if path.is_absolute() else Path(root) / path

    def check(word: str) -> tuple[str, str]:
        try:
            path = place(word)
            return (
                ("", problem)
                if (problem := image_error(path))
                else (str(path.resolve()), "")
            )
        except (OSError, RuntimeError, ValueError) as exc:
            return "", f"{word}: cannot be read ({exc})"

    whole, _ = check(text)
    if whole:
        return [whole], []
    try:
        words = shlex.split(text)
    except ValueError:  # an apostrophe in a name: what's up.png
        words = [text]
    paths: list[str] = []
    errors: list[str] = []
    for word in words:
        path, problem = check(word)
        if path:
            paths.append(path)
        else:
            errors.append(problem)
    return paths, errors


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


def _noted(message: dict, paths: list[str], reason: str) -> dict:
    out = {key: value for key, value in message.items() if key != "images"}
    text = str(out.get("content") or "")
    names = ", ".join(Path(path).name for path in paths)
    out["content"] = (
        text + "\n" if text else ""
    ) + f"[image not shown: {names} ({reason})]"
    return out


def prepare(messages: list[dict], *, vision: bool, keep: int = 3) -> list[dict]:
    """The messages for one call: no images for a model that takes none, else only the latest `keep`."""
    out: list[dict] = []
    left = max(0, keep)
    for message in reversed(messages):
        paths = message_images(message)
        if not paths:
            out.append(message)
        elif not vision:
            out.append(_noted(message, paths, "this model does not take images"))
        else:
            usable = [path for path in paths if not image_error(path)]
            shown = usable[len(usable) - left :] if left else []
            left -= len(shown)
            dropped = [path for path in paths if path not in shown]
            item = (
                _noted(message, dropped, "older or missing, no longer attached")
                if dropped
                else dict(message)
            )
            if shown:
                item["images"] = shown
            else:
                item.pop("images", None)
            out.append(item)
    out.reverse()
    return out


def hf_content(message: dict) -> object:
    """Content for a transformers chat template: parts when the message shows images, else unchanged."""
    paths = message_images(message)
    if not paths:
        return message.get("content")
    text = [{"type": "text", "text": str(message.get("content") or "")}]
    images = [{"type": "image", "path": path} for path in paths]
    # A tool result reads as its text, then what it shows. A user turn puts the image first.
    return text + images if message.get("role") == "tool" else images + text


def data_url(path: str | Path) -> str:
    file = Path(path)
    return f"data:{IMAGE_TYPES[file.suffix.lower()]};base64," + base64.b64encode(
        file.read_bytes()
    ).decode("ascii")


def split_data_url(url: str) -> tuple[str, str]:
    """("image/png", base64) of a data URL, or ("", "") for anything else."""
    head, sep, data = str(url).partition(";base64,")
    if not sep or not head.startswith("data:"):
        return "", ""
    return head[len("data:") :], data


def openai_content(text: str, paths: list[str]) -> list[dict]:
    """Content parts in the OpenAI chat format, images as data URLs."""
    parts: list[dict] = [
        {"type": "image_url", "image_url": {"url": data_url(path)}} for path in paths
    ]
    return parts + [{"type": "text", "text": text}]
