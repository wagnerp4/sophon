"""`sophon-cli acp`: run Sophon as an agent for a program that speaks the Agent Client Protocol.

The options it does not name are chat options, as for `sophon-cli serve`.
"""

from __future__ import annotations

import os
import signal
from pathlib import Path
from typing import TYPE_CHECKING

import click

from cli.host.launch import START_ENV_KEY

if TYPE_CHECKING:
    from cli.serve.sessions import SessionStore

DEFAULT_APPROVAL_TIMEOUT_S = 300.0
# More than the app: a client does not say when it is done with a chat.
MAX_CHATS = 32


@click.command(
    "acp",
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
@click.argument("chat_args", nargs=-1, type=click.UNPROCESSED)
@click.pass_context
def acp_command(
    context: click.Context, approval_timeout: float, chat_args: tuple[str, ...]
) -> None:
    """Run as an ACP agent over stdin and stdout, for Orca, Zed and others. Not for typing."""
    from cli.acp.rpc import Connection, claim_stdio

    # Before anything of the engine loads: what that prints must not reach the client.
    reader, writer = claim_stdio()

    from cli.acp.server import AcpServer
    from cli.terminal import parse_chat_argv

    parse_chat_argv(list(chat_args))  # a wrong option ends the start with its message
    start_env = context.meta.get(START_ENV_KEY)

    def open_store(folder: Path) -> SessionStore:
        _enter(folder, start_env)
        return _store(list(chat_args), approval_timeout)

    # So the chats are saved when the client ends this process with a signal.
    signal.signal(signal.SIGTERM, _stop)
    server = AcpServer(Connection(reader, writer), open_store, version=_version())
    try:
        server.run()
    except KeyboardInterrupt:
        pass


def _version() -> str:
    from importlib import metadata

    try:
        return metadata.version("sophon")
    except metadata.PackageNotFoundError:
        return "unknown"


def _stop(_signal: int, _frame: object) -> None:
    raise SystemExit(0)


def _enter(folder: Path, start_env: dict[str, str] | None) -> None:
    """Work in this folder. The .env of the folder the client started us in must not come along."""
    from cli.host.open_project import project_root_for
    from cli.native.switch import enter_project

    try:
        started_in = project_root_for(Path.cwd())
    except OSError:
        started_in = None  # that folder is gone
    if start_env is not None and started_in != project_root_for(folder):
        os.environ.clear()
        os.environ.update(start_env)
    enter_project(folder)


def _store(chat_argv: list[str], approval_timeout_s: float) -> SessionStore:
    """The chats of the current folder's project: the same ones that the app shows."""
    from cli.serve.controls import Choices
    from cli.serve.engine import chat_engine_factory
    from cli.serve.saved_chats import default_chat_folder, settings_path
    from cli.serve.sessions import SessionStore
    from cli.terminal import parse_chat_argv

    params = parse_chat_argv(chat_argv)
    return SessionStore(
        chat_engine_factory(params, Choices(settings_path(), keep=False)),
        approval_timeout_s=approval_timeout_s,
        max_sessions=MAX_CHATS,
        chats=default_chat_folder(params.memory_db),
    )
