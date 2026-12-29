"""`sophon-cli serve`: start the local browser front end on 127.0.0.1 and open it.

Options it names are serve's own. Any other option is a chat option, passed to the same parser
as `sophon-cli chat` (for example --backend and --model), so a served session runs the same model
and settings as a terminal one.
"""

from __future__ import annotations

import sys
import webbrowser

import click

from cli.serve.security import new_token

DEFAULT_APPROVAL_TIMEOUT_S = 300.0


@click.command(
    "serve",
    context_settings={
        "help_option_names": ["-h", "--help"],
        "ignore_unknown_options": True,
    },
)
@click.option(
    "--port",
    type=click.IntRange(0, 65535),
    default=0,
    show_default="an ephemeral port",
    help="Port on 127.0.0.1. 0 picks a free one.",
)
@click.option("--no-open", is_flag=True, help="Print the URL; do not open a browser.")
@click.option(
    "--approval-timeout",
    type=click.FloatRange(min=0.0, min_open=True),
    default=DEFAULT_APPROVAL_TIMEOUT_S,
    show_default=True,
    help="Seconds an approval waits for an answer before it is denied.",
)
@click.argument("chat_args", nargs=-1, type=click.UNPROCESSED)
def serve_command(
    port: int, no_open: bool, approval_timeout: float, chat_args: tuple[str, ...]
) -> None:
    """Serve the chat app in a browser on this machine only. Chat options pass through."""
    raise SystemExit(
        run_serve(
            port=port,
            open_browser=not no_open,
            approval_timeout_s=approval_timeout,
            chat_argv=list(chat_args),
        )
    )


def run_serve(
    *, port: int, open_browser: bool, approval_timeout_s: float, chat_argv: list[str]
) -> int:
    """Run the server until Ctrl-C. Returns the exit code."""
    from cli.serve.app import ServeApp
    from cli.serve.app_settings import AppSettings, preferences_path
    from cli.serve.controls import Choices
    from cli.serve.engine import chat_engine_factory
    from cli.serve.http import ServeHTTPServer
    from cli.serve.saved_chats import default_chat_folder, settings_path
    from cli.serve.sessions import SessionStore
    from cli.terminal import parse_chat_argv

    params = parse_chat_argv(chat_argv)
    settings = AppSettings(preferences_path())
    token = new_token()
    server = ServeHTTPServer(port)
    store = SessionStore(
        chat_engine_factory(params, Choices(settings_path()), settings),
        approval_timeout_s=approval_timeout_s,
        chats=default_chat_folder(params.memory_db),
    )
    server.app = ServeApp(token=token, port=server.port, store=store, settings=settings)
    # The token rides in the fragment: a browser never sends it to the server as part of the URL.
    url = f"http://127.0.0.1:{server.port}/#token={token}"
    print(f"sophon serve is running on 127.0.0.1:{server.port}.", flush=True)
    print(f"Open this link in a browser on this machine:\n  {url}", flush=True)
    print("Keep this terminal open. Ctrl-C stops the server.", flush=True)
    if open_browser:
        try:
            webbrowser.open(url)
        except webbrowser.Error as exc:
            print(
                f"(could not open a browser: {exc}; use the link above)",
                file=sys.stderr,
            )
    try:
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        print("(stopping)", file=sys.stderr, flush=True)
    finally:
        store.close()
        server.server_close()
    return 0
