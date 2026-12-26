"""`sophon-cli chat --interface inline`: the chat in the normal terminal scrollback."""

from __future__ import annotations

from cli.chat import ChatCliParams, run_chat
from cli.inline_view import stdio_view

INLINE_BANNER_WIDTH = 78


def run(params: ChatCliParams) -> None:
    view = stdio_view()
    with view:
        # The startup box is drawn at the view's width, so it does not wrap in an 80-column window.
        run_chat(params, io=view.io(), banner_width=INLINE_BANNER_WIDTH)
