"""Images in chat messages.

A message carries the files it shows under an "images" key, next to its text:

    {"role": "user", "content": "what is wrong here?", "images": ["/abs/shot.png"]}

History, logs and memory keep seeing plain text. The content parts a backend wants are built only
on the way out, by the functions here. Stdlib only.

A path is sent only with the bytes it had when it was attached: `attach` records their hash, and
`image_bytes` reads the file again without following a final link and refuses anything else. A
confined command that swaps an attached file for a link to a host file sends nothing.
"""

from __future__ import annotations

import base64
import hashlib
import os
import shlex
import stat
from pathlib import Path

IMAGE_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
}
# Anthropic's API takes at most 5 MB per image, counted on the base64 text: 3.75 MB of bytes.
MAX_IMAGE_BYTES = 5 * 1024 * 1024 * 3 // 4
_MAGIC = {
    "image/png": (b"\x89PNG\r\n\x1a\n",),
    "image/jpeg": (b"\xff\xd8\xff",),
    "image/gif": (b"GIF87a", b"GIF89a"),
}
# path -> sha256 of the bytes it held when attached. One process is one session.
_ATTACHED: dict[str, str] = {}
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


def _read(path: str | Path) -> bytes | None:
    """The file's bytes, read once: no final link, no FIFO or device, nothing over the cap."""
    # O_BINARY: on Windows a text-mode read refuses every PNG and cuts other images at 0x1A.
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path, flags)
    except (OSError, ValueError):
        return None
    try:
        with os.fdopen(fd, "rb") as file:
            if not stat.S_ISREG(os.fstat(file.fileno()).st_mode):
                return None
            data = file.read(MAX_IMAGE_BYTES + 1)
    except OSError:
        return None
    return data if len(data) <= MAX_IMAGE_BYTES else None


def _looks_like(path: str | Path, data: bytes) -> bool:
    kind = IMAGE_TYPES[Path(path).suffix.lower()]
    if kind == "image/webp":
        return data[:4] == b"RIFF" and data[8:12] == b"WEBP"
    return data.startswith(_MAGIC[kind])


def attach(path: str | Path) -> str:
    """Record what this file holds now, so only that is ever sent. Returns why not, or ""."""
    problem = image_error(path)
    if problem:
        return problem
    data = _read(path)
    if data is None:
        return f"{Path(path).name}: cannot be read"
    if not _looks_like(path, data):
        return f"{Path(path).name}: not a {Path(path).suffix.lower()} image"
    _ATTACHED[str(path)] = hashlib.sha256(data).hexdigest()
    return ""


def image_bytes(path: str | Path) -> bytes | None:
    """The bytes attached under this path, or None if it was never attached or has changed since."""
    digest = _ATTACHED.get(str(path))
    data = _read(path) if digest else None
    if data is None or hashlib.sha256(data).hexdigest() != digest:
        return None
    return data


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
            path = place(word).resolve()
            return ("", problem) if (problem := attach(path)) else (str(path), "")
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
            if path not in paths:
                paths.append(path)
        else:
            errors.append(problem)
    return paths, errors


def message_images(message: dict) -> list[str]:
    raw = message.get("images")
    return [str(item) for item in raw] if isinstance(raw, (list, tuple)) else []


def vision_setting(raw: str) -> str:
    """on, off or auto. Anything else is off: a misspelt "false" must not send images."""
    value = str(raw or "").strip().lower() or "auto"
    if value in ("on", "off", "auto"):
        return value
    return "on" if value in ("1", "true", "yes") else "off"


def vision_enabled(
    backend_id: str, *, hf_takes_images: bool = False, override: str = "auto"
) -> bool:
    """auto: an in-process model by its type, hosted APIs yes. A local server is asked before
    this (cli.agent_runtime.vision_on); without an answer no."""
    override = vision_setting(override)
    if backend_id == "hf":
        # A text-only chat template cannot take image parts.
        return hf_takes_images and override != "off"
    if override in ("on", "off"):
        return override == "on"
    return backend_id in API_BACKENDS_WITH_VISION


def image_keep() -> int:
    """How many images go out with one call besides the last ones that the user sent, which all do.
    Older ones are replaced by a note. 0 sends none."""
    raw = os.environ.get("SOPHON_IMAGE_KEEP", "").strip()
    return int(raw) if raw.isascii() and raw.isdigit() else 3


def _noted(message: dict, paths: list[str], reason: str) -> dict:
    out = {key: value for key, value in message.items() if key != "images"}
    text = str(out.get("content") or "")
    names = ", ".join(Path(path).name for path in paths)
    out["content"] = (
        text + "\n" if text else ""
    ) + f"[image not shown: {names} ({reason})]"
    return out


def prepare(messages: list[dict], *, vision: bool, keep: int = 3) -> list[dict]:
    """The messages for one call: no images for a model that takes none, else those of the last
    user message that has some, and the latest `keep` of the others."""
    out: list[dict] = []
    left = max(0, keep)
    # Not simply the last user message: the tool loop writes some of its own.
    asked = next(
        (m for m in reversed(messages) if m.get("role") == "user" and message_images(m)), None
    )
    for message in reversed(messages):
        paths = message_images(message)
        if not paths:
            out.append(message)
        elif not vision:
            out.append(_noted(message, paths, "this model does not take images"))
        else:
            # The latest first, and only as many as are still wanted: older ones are not read.
            shown: list[str] = []
            own = keep > 0 and message is asked
            for path in reversed(paths):
                if len(shown) >= left and not own:
                    break
                if path not in shown and image_bytes(path) is not None:
                    shown.insert(0, path)
            left -= 0 if own else len(shown)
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
    """Content for a transformers chat template: parts when the message shows images, else unchanged.
    The image goes in as a data URL, so the processor never opens the path itself."""
    paths = message_images(message)
    if not paths:
        return message.get("content")
    text = [{"type": "text", "text": str(message.get("content") or "")}]
    images = [{"type": "image", "url": url} for url in map(data_url, paths) if url]
    # A tool result reads as its text, then what it shows. A user turn puts the image first.
    return text + images if message.get("role") == "tool" else images + text


def data_url(path: str | Path) -> str:
    """The attached bytes as a data URL, or "" when the file is no longer what was attached."""
    data = image_bytes(path)
    if data is None:
        return ""
    kind = IMAGE_TYPES[Path(path).suffix.lower()]
    return f"data:{kind};base64," + base64.b64encode(data).decode("ascii")


def split_data_url(url: str) -> tuple[str, str]:
    """("image/png", base64) of a data URL, or ("", "") for anything else."""
    head, sep, data = str(url).partition(";base64,")
    if not sep or not head.startswith("data:"):
        return "", ""
    return head[len("data:") :], data


def openai_content(text: str, paths: list[str]) -> list[dict]:
    """Content parts in the OpenAI chat format, images as data URLs."""
    parts: list[dict] = [
        {"type": "image_url", "image_url": {"url": url}}
        for url in map(data_url, paths)
        if url
    ]
    return parts + [{"type": "text", "text": text}]
