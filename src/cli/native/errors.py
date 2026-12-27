"""The page shown when a double-clicked Sophon cannot start, so a failure is never a silent exit."""

from __future__ import annotations

import html
from pathlib import Path


def startup_error_html(message: str, log_path: Path) -> str:
    """A small page with the message and the log path. The text is escaped; no script, no links."""
    return (
        '<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">'
        "<meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'none'; style-src 'unsafe-inline'\">"
        "<title>Sophon could not start</title></head>"
        '<body style="background:#07090d;color:#a9b6c7;font-family:system-ui,sans-serif;'
        'margin:0;padding:28px;">'
        '<h1 style="color:#8fb6ff;font-size:20px;font-weight:600;margin:0 0 14px;">'
        "Sophon could not start</h1>"
        f'<p style="white-space:pre-wrap;line-height:1.5;margin:0 0 18px;">{html.escape(message)}</p>'
        f'<p style="color:#8b98aa;font-size:13px;">Details are in <code>{html.escape(str(log_path))}</code>.</p>'
        "</body></html>"
    )
