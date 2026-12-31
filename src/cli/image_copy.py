"""Checks an image file before a model gets it, and makes a copy that every model takes.

One damaged image makes a backend refuse the whole request, so the file is opened first. The library
that does it is native code and the file can come from anyone: this file, started as a script, gets
the bytes on stdin in a process of its own and prints one JSON object, as pdf_text does.
"""

from __future__ import annotations

import base64
import io
import json
import sys
import warnings
from typing import Any

FORMATS = ("PNG", "JPEG", "GIF", "WEBP", "TIFF", "BMP")
LONGEST_SIDE = 1600  # dots of a copy; the models shrink larger ones anyway
MOST_DOTS = 8000  # on a side: Anthropic's API refuses more
MOST_IN_ALL = 150_000_000  # dots; more is refused, it would fill the memory


def is_answer(found: object) -> bool:
    """Whether this is what image_answer returns for an image that could be opened."""
    if not isinstance(found, dict) or type(found.get("pages")) is not int:
        return False
    picture = found.get("picture")
    try:
        return picture is None or bool(base64.b64decode(picture, validate=True))
    except (TypeError, ValueError):
        return False


def image_answer(data: bytes, number: int, copy: bool) -> dict[str, Any]:
    """The count of pages (only a TIFF has several), and a JPEG of one in base64: when copy says so
    or the image has too many dots. Otherwise None, the file can be sent. Or an error."""
    from PIL import Image

    warnings.simplefilter("ignore")
    Image.MAX_IMAGE_PIXELS = None  # its own size is checked here, before it is decoded
    image = Image.open(io.BytesIO(data), formats=FORMATS)
    count = getattr(image, "n_frames", 1) if image.format == "TIFF" else 1
    if number > count:
        return {"error": f"the image has only {count} page{'' if count == 1 else 's'}"}
    if number > 1:
        image.seek(number - 1)
    if image.width * image.height > MOST_IN_ALL:
        return {
            "error": f"the image is too large ({image.width} x {image.height} dots)"
        }
    image.load()
    if not copy and max(image.size) <= MOST_DOTS:
        return {"pages": count, "picture": None}
    return {"pages": count, "picture": _jpeg(image)}


def _jpeg(image: Any) -> str:
    from PIL import Image, ImageOps

    if image.mode.startswith(("I", "F")):  # 16 bits and more for a dot
        high = image.getextrema()[1]
        wide = image.convert("F").point(lambda dot: dot * (255 / max(high, 1)))
        image = wide.convert("L")
    if image.mode == "P" or "transparency" in image.info:
        image = image.convert("RGBA")
    image = ImageOps.exif_transpose(image)
    image.thumbnail((LONGEST_SIDE, LONGEST_SIDE))
    if image.mode in ("RGBA", "LA", "PA"):
        clear = image.convert("RGBA")
        image = Image.new("RGB", clear.size, "white")
        image.paste(clear, mask=clear.getchannel("A"))
    out = io.BytesIO()
    image.convert("RGB").save(out, "JPEG", quality=85)
    return base64.b64encode(out.getvalue()).decode("ascii")


def _child() -> None:
    try:
        found = image_answer(
            sys.stdin.buffer.read(), int(sys.argv[1]), sys.argv[3] == "copy"
        )
    # Whatever fails in the library is the file's fault, and the user is told.
    except Exception as exc:  # noqa: BLE001
        found = {"error": f"the image could not be read ({type(exc).__name__})"}
    json.dump(found, sys.stdout)


if __name__ == "__main__":
    _child()
