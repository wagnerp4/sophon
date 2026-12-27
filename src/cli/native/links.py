"""Where a navigation inside the native window may go: the app's own page, or the system browser."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from urllib.parse import urlsplit

APP_HOST = "127.0.0.1"


class LinkAction(Enum):
    """What the window does with a URL it is about to load."""

    STAY = "stay"  # the app's own page (or a blank page): load it here
    OPEN_EXTERNAL = "open-external"  # an http(s) link to another site: system browser
    REFUSE = "refuse"  # any other scheme (file:, javascript:, ...): neither window nor browser


@dataclass(frozen=True)
class LinkDecision:
    action: LinkAction
    url: str


def decide_link(url: str, app_port: int) -> LinkDecision:
    """Classify a URL the window is asked to load. Pure: no window, no browser."""
    parts = urlsplit(url)
    if url in ("", "about:blank"):
        return LinkDecision(LinkAction.STAY, url)
    if parts.scheme == "http" and parts.hostname == APP_HOST and parts.port == app_port:
        return LinkDecision(LinkAction.STAY, url)
    if parts.scheme in ("http", "https") and parts.hostname:
        return LinkDecision(LinkAction.OPEN_EXTERNAL, url)
    return LinkDecision(LinkAction.REFUSE, url)
