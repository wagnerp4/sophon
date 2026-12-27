"""`sophon-cli app`: the chat app in a native window. Chat options pass through, as for serve."""

from __future__ import annotations

import logging
import sys
from pathlib import Path

import click

from cli.serve.command import DEFAULT_APPROVAL_TIMEOUT_S


@click.command(
    "app",
    context_settings={
        "help_option_names": ["-h", "--help"],
        "ignore_unknown_options": True,
    },
)
@click.option(
    "--approval-timeout",
    type=click.FloatRange(min=0.0, min_open=True),
    default=DEFAULT_APPROVAL_TIMEOUT_S,
    show_default=True,
    help="Seconds an approval waits for an answer before it is denied.",
)
@click.option("--debug", is_flag=True, help="Open the web inspector (developer tools).")
@click.argument("chat_args", nargs=-1, type=click.UNPROCESSED)
def app_command(
    approval_timeout: float, debug: bool, chat_args: tuple[str, ...]
) -> None:
    """Open Sophon in its own window for this project. Chat options pass through."""
    raise SystemExit(
        run_app(
            approval_timeout_s=approval_timeout,
            debug=debug,
            chat_argv=list(chat_args),
        )
    )


def run_app(*, approval_timeout_s: float, debug: bool, chat_argv: list[str]) -> int:
    """Run the window until it closes. Returns the exit code."""
    from cli.native.lock import ProjectAlreadyOpen, project_lock
    from cli.native.server import start_server
    from cli.native.shell import ShellMissing, WindowCloser, load_webview, run_window
    from cli.native.state import load_geometry, lock_path_for, native_state_dir
    from cli.serve.engine import chat_engine_factory
    from cli.terminal import parse_chat_argv

    try:
        webview = load_webview()
    except ShellMissing as exc:
        print(exc, file=sys.stderr)
        return 1

    state_dir = native_state_dir()
    _log_to_file(state_dir / "logs" / "app.log")
    project = Path.cwd().resolve()
    geometry_path = state_dir / "window.json"
    factory = chat_engine_factory(parse_chat_argv(chat_argv))
    try:
        with project_lock(lock_path_for(project, state_dir)):
            closer = WindowCloser()
            server = start_server(
                factory,
                approval_timeout_s=approval_timeout_s,
                on_quit=closer.request_close,
            )
            try:
                run_window(
                    webview,
                    start_url=server.start_url,
                    app_port=server.port,
                    geometry=load_geometry(geometry_path),
                    save_path=geometry_path,
                    debug=debug,
                    closer=closer,
                )
            finally:
                server.stop()
    except ProjectAlreadyOpen:
        print(
            f"Sophon is already open for {project}. Close its window first.",
            file=sys.stderr,
        )
        return 1
    return 0


def _log_to_file(path: Path) -> None:
    """A double-clicked app has no terminal: the log file is where errors go."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handler = logging.FileHandler(path, encoding="utf-8")
    handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    )
    logging.getLogger("cli.native").addHandler(handler)
    logging.getLogger("cli.native").setLevel(logging.INFO)
