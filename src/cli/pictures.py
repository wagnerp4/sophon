"""Pictures for a model that can see: an image file, or the pages of a PDF that hold no text.

editor_read leaves them on the session (tool_images), and the tool loop sends them with the result.
"""

from __future__ import annotations

import atexit
import base64
import shutil
import tempfile
from pathlib import Path

from cli import image_copy
from cli.pdf_text import PdfError, content, page_as_picture, read_pdf_pages, run_parser

MAX_PICTURES = 3  # in one answer
_folder: Path | None = None


def pictures_wanted(state: object) -> int:
    """How many pictures one answer may show to this session's model. 0: it cannot see."""
    from cli.agent_runtime import vision_on
    from processing.vision.images import image_keep

    if not hasattr(state, "tool_images") or not vision_on(state):
        return 0
    return min(MAX_PICTURES, image_keep())


def read_pdf_for(state: object, path: Path, page: int, look: bool) -> str:
    """The text of a PDF from a page on, with pictures of the pages that need one. look: the page
    itself, whatever text it has. Raises ValueError and OSError."""
    wanted = pictures_wanted(state)
    if look and not wanted:
        raise PdfError("this model is not sent images, so it cannot look at a page")
    if look:
        text, shown = page_as_picture(path, page)
    else:
        text, shown = read_pdf_pages(path, page, wanted)
    if shown:
        state.tool_images = [
            _keep(f"{path.name[:80]}-page-{number}.jpg", picture)
            for number, picture in shown.items()
        ]
    return text


def show_image(state: object, path: Path, page: int = 1) -> str:
    """Leaves an image file for the model. page: of a TIFF. Raises ValueError and OSError."""
    from processing.vision.images import attach

    if not pictures_wanted(state):
        raise PdfError(
            f"{path} is an image, so it cannot be read as text, and this model is not sent images"
        )
    # A file too large for a model's API, a type that it does not take, or a name that says another.
    mode = "copy" if attach(path) else "check"
    found = run_parser(
        Path(image_copy.__file__),
        content(path, "image"),
        page,
        "image",
        image_copy.is_answer,
        mode,
    )
    if found["picture"] is None and mode == "check":
        state.tool_images = [str(path)]
        return f"{path.name} (image, shown with this result)"
    if found["picture"] is None:
        raise PdfError("the image is damaged and could not be read")
    state.tool_images = [_keep(f"{path.name[:80]}.jpg", found["picture"])]
    said = f"{path.name} (image, a copy that you can see is shown with this result)"
    if found["pages"] > 1:
        said += f"\n(page {page} of {found['pages']}; call editor_read with page= for another)"
    return said


def _keep(name: str, picture: str) -> str:
    """Writes a picture where only the user can read it, until Sophon ends: a later call sends it
    once more. picture: base64."""
    global _folder
    if _folder is None or not _folder.is_dir():
        _folder = Path(tempfile.mkdtemp(prefix="sophon-pictures-"))
        atexit.register(shutil.rmtree, _folder, ignore_errors=True)
    path = Path(tempfile.mkdtemp(dir=_folder)) / name
    path.write_bytes(base64.b64decode(picture))
    return str(path)
