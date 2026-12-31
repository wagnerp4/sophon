"""The copy of an image file that a model gets: a JPEG that every model takes.

One image that a backend cannot decode makes it refuse the whole request, and each decoder accepts
other files. So no file is sent as it is. The copy also leaves out what a photo says about where it
was taken. The library that opens it is native code and the file can come from anyone: this file,
started as a script, gets the bytes on stdin in a process of its own and prints one JSON object, as
pdf_text does.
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
MOST_IN_ALL = 150_000_000  # dots; more is refused, it would fill the memory


def is_answer(found: object) -> bool:
    """Whether this is what image_answer returns for an image that could be opened."""
    if not isinstance(found, dict) or type(found.get("pages")) is not int:
        return False
    try:
        return bool(base64.b64decode(found.get("picture"), validate=True))
    except (TypeError, ValueError):
        return False


def image_answer(data: bytes, number: int) -> dict[str, Any]:
    """The count of pages (only a TIFF has several) and a JPEG of one in base64, or an error."""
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
    return {"pages": count, "picture": _jpeg(image)}


def _jpeg(image: Any) -> str:
    from PIL import Image, ImageOps

    if image.mode.startswith(("I", "F")):  # 16 bits and more for a dot
        high = image.getextrema()[1]
        wide = image.convert("F").point(lambda dot: dot * (255 / max(high, 1)))
        image = wide.convert("L")
    if image.mode == "1":  # or the strokes of a scan break when it is made smaller
        image = image.convert("L")
    if image.mode == "P" or "transparency" in image.info:
        image = image.convert("RGBA")
    image = ImageOps.exif_transpose(image)
    image.thumbnail((LONGEST_SIDE, LONGEST_SIDE))
    if image.mode in ("RGBA", "LA", "PA"):
        clear = image.convert("RGBA")
        image = Image.new("RGB", clear.size, "white")
        image.paste(clear, mask=clear.getchannel("A"))
    image = image.convert("RGB")
    image.info = {}  # a comment in the file would be saved again
    out = io.BytesIO()
    image.save(out, "JPEG", quality=90)
    return base64.b64encode(out.getvalue()).decode("ascii")


def _child() -> None:
    try:
        found = image_answer(sys.stdin.buffer.read(), int(sys.argv[1]))
    # Whatever fails in the library is the file's fault, and the user is told.
    except Exception as exc:  # noqa: BLE001
        found = {"error": f"the image could not be read ({type(exc).__name__})"}
    json.dump(found, sys.stdout)


if __name__ == "__main__":
    _child()
