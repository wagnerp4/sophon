"""The serve layer, started inside the app process for the native window only."""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from cli.serve.app import ServeApp
from cli.serve.app_settings import AppSettings
from cli.serve.http import ServeHTTPServer
from cli.serve.saved_chats import ChatFolder
from cli.serve.security import new_token
from cli.serve.sessions import EngineFactory, SessionStore

if TYPE_CHECKING:
    from cli.native.switch import ProjectSwitch

SERVE_POLL_INTERVAL_S = 0.5
SHUTDOWN_JOIN_S = 5.0


@dataclass
class RunningServer:
    """A serve server on 127.0.0.1 with its own token. Call stop() when the window closes."""

    port: int
    token: str
    _server: ServeHTTPServer
    _thread: threading.Thread
    _store: SessionStore

    @property
    def app_url(self) -> str:
        """The page address. It names no secret; the window adds the token in the fragment."""
        return f"http://127.0.0.1:{self.port}/?shell=app"

    @property
    def start_url(self) -> str:
        """The address the window loads first. The token rides in the fragment, as with serve."""
        return f"{self.app_url}#token={self.token}"

    @property
    def blank_url(self) -> str:
        """An empty page of this server. Not about:blank, which pywebview takes for a local file: it
        would then share the folder the app was started in, without a token."""
        return f"http://127.0.0.1:{self.port}/blank.html"

    def stop(self) -> None:
        """Stop accepting requests, end open sessions, and release the port."""
        self._server.shutdown()
        self._thread.join(timeout=SHUTDOWN_JOIN_S)
        self._store.close()
        self._server.server_close()


def start_server(
    factory: EngineFactory,
    *,
    approval_timeout_s: float,
    on_quit: Callable[[], None],
    on_attention: Callable[[int, bool], None] | None = None,
    chats: ChatFolder | None = None,
    projects: ProjectSwitch | None = None,
    settings: AppSettings | None = None,
) -> RunningServer:
    """Bind an ephemeral loopback port and serve in a background thread."""
    server = ServeHTTPServer(0)
    token = new_token()
    store = SessionStore(factory, approval_timeout_s=approval_timeout_s, chats=chats)
    server.app = ServeApp(
        token=token,
        port=server.port,
        store=store,
        on_quit=on_quit,
        on_attention=on_attention,
        projects=projects,
        settings=settings,
    )
    thread = threading.Thread(
        target=server.serve_forever,
        kwargs={"poll_interval": SERVE_POLL_INTERVAL_S},
        name="sophon-native-serve",
        daemon=True,
    )
    thread.start()
    return RunningServer(server.port, token, server, thread, store)
