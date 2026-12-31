"""`sophon-cli app`: the chat app in a native window. Chat options pass through, as for serve.

`--install` and `--uninstall` write or remove a double-click entry for this installation. The entry
starts `app --launcher`, which opens the last project used, or asks for a folder when there is none.
"""

from __future__ import annotations

import logging
import os
import subprocess
import sys
from collections.abc import Mapping
from contextlib import ExitStack
from pathlib import Path
from typing import TYPE_CHECKING, Any

import click

from cli.host.launch import START_ENV_KEY
from cli.host.open_project import project_root_for
from cli.serve.command import DEFAULT_APPROVAL_TIMEOUT_S

if TYPE_CHECKING:
    from cli.native.switch import ProjectSwitch

log = logging.getLogger(__name__)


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
@click.option(
    "--install",
    is_flag=True,
    help="Add a double-click Sophon for this installation (macOS app, Start Menu entry, or menu launcher).",
)
@click.option(
    "--uninstall",
    is_flag=True,
    help="Remove the double-click entry that --install wrote.",
)
@click.option(
    "--launcher", is_flag=True, hidden=True, help="Started by the double-click entry."
)
@click.option(
    "--project",
    type=click.Path(path_type=Path),
    default=None,
    help="Open this folder instead of the current one.",
)
@click.argument("chat_args", nargs=-1, type=click.UNPROCESSED)
def app_command(
    approval_timeout: float,
    debug: bool,
    install: bool,
    uninstall: bool,
    launcher: bool,
    project: Path | None,
    chat_args: tuple[str, ...],
) -> None:
    """Open Sophon in its own window. Chat options pass through."""
    if install and uninstall:
        raise click.UsageError("--install and --uninstall cannot be used together")
    if install:
        raise SystemExit(run_install())
    if uninstall:
        raise SystemExit(run_uninstall())
    raise SystemExit(
        run_app(
            approval_timeout_s=approval_timeout,
            debug=debug,
            chat_argv=list(chat_args),
            launcher=launcher,
            project=project,
            start_env=click.get_current_context().meta.get(START_ENV_KEY),
        )
    )


def run_install() -> int:
    """Write the double-click entry for this installation. Returns the exit code."""
    from cli.native.install import (
        ForeignApp,
        LauncherSpec,
        UnsupportedPlatform,
        install,
    )
    from cli.native.state import native_state_dir

    spec = LauncherSpec(python=Path(sys.executable), version=_package_version())
    try:
        written = install(spec, home=Path.home(), state_dir=native_state_dir())
    except (ForeignApp, UnsupportedPlatform) as exc:
        print(exc, file=sys.stderr)
        return 1
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"Could not add the Sophon entry: {exc}", file=sys.stderr)
        return 1
    for path in written:
        print(f"Wrote {path}")
    return 0


def run_uninstall() -> int:
    """Remove the double-click entry. Running it again removes nothing and succeeds."""
    from cli.native.install import ForeignApp, UnsupportedPlatform, uninstall
    from cli.native.state import native_state_dir

    try:
        removed = uninstall(home=Path.home(), state_dir=native_state_dir())
    except (ForeignApp, UnsupportedPlatform) as exc:
        print(exc, file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"Could not remove the Sophon entry: {exc}", file=sys.stderr)
        return 1
    for path in removed:
        print(f"Removed {path}")
    if not removed:
        print("No Sophon entry was installed.")
    return 0


def _package_version() -> str:
    from importlib.metadata import PackageNotFoundError, version

    try:
        return version("sophon")
    except PackageNotFoundError:
        return "0.0.0"


def run_app(
    *,
    approval_timeout_s: float,
    debug: bool,
    chat_argv: list[str],
    launcher: bool = False,
    project: Path | None = None,
    start_env: Mapping[str, str] | None = None,
) -> int:
    """Run the window until it closes. Returns the exit code.

    When another project was chosen in the window, this process starts again there, with start_env:
    the environment from before a project's .env was read.
    """
    from cli.native.switch import start_again, start_command

    env = dict(os.environ if start_env is None else start_env)
    chosen = _run(
        approval_timeout_s=approval_timeout_s,
        debug=debug,
        chat_argv=chat_argv,
        launcher=launcher,
        project=project,
    )
    if isinstance(chosen, int):
        return chosen
    command = start_command(
        chosen,
        approval_timeout_s=approval_timeout_s,
        debug=debug,
        chat_argv=chat_argv,
    )
    try:
        return start_again(command, env)
    except OSError as exc:
        log.exception("the other project could not be opened")
        print(f"Sophon could not open {chosen}: {exc}", file=sys.stderr)
        return 1


def _run(
    *,
    approval_timeout_s: float,
    debug: bool,
    chat_argv: list[str],
    launcher: bool,
    project: Path | None,
) -> int | Path:
    """One window. Returns the exit code, or the project folder to open next."""
    from cli.native.shell import ShellMissing, load_webview, set_windows_app_id
    from cli.native.state import native_state_dir
    from cli.native.switch import enter_project
    from cli.serve.app_settings import AppSettings, preferences_path
    from cli.serve.controls import Choices
    from cli.serve.engine import chat_engine_factory
    from cli.serve.saved_chats import settings_path
    from cli.terminal import parse_chat_argv

    state_dir = native_state_dir()
    _log_to_file(state_dir / "logs" / "app.log")
    try:
        webview = load_webview()
    except ShellMissing as exc:
        log.error("the native window is not installed: %s", exc)
        print(exc, file=sys.stderr)
        return 1
    set_windows_app_id()
    params = parse_chat_argv(chat_argv)
    settings = AppSettings(preferences_path())
    factory = chat_engine_factory(params, Choices(settings_path()), settings)
    context = _Context(
        webview=webview,
        factory=factory,
        settings=settings,
        state_dir=state_dir,
        approval_timeout_s=approval_timeout_s,
        debug=debug,
        memory_db=params.memory_db,
        launcher=launcher,
    )
    try:
        if project is not None:
            enter_project(project)
        if launcher and project is None:
            return _run_from_launcher(context)
        return _run_in_project(context, project_root_for(Path.cwd()))
    except OSError as exc:
        # Port or state folder problems: a double-clicked app must say so, not exit silently.
        log.exception("sophon app could not start")
        _cannot_start(context, f"Sophon could not start: {exc}")
        return 1


def _cannot_start(context: _Context, message: str) -> None:
    """Say why: in a window when the app was started without a terminal."""
    if not context.launcher:
        print(message, file=sys.stderr)
        return
    from cli.native.errors import startup_error_html
    from cli.native.shell import show_startup_error

    show_startup_error(
        context.webview,
        startup_error_html(message, context.state_dir / "logs" / "app.log"),
    )


class _Context:
    """What one run needs, passed as one value so the helpers stay short."""

    def __init__(
        self,
        *,
        webview: Any,
        factory: Any,
        settings: Any,
        state_dir: Path,
        approval_timeout_s: float,
        debug: bool,
        memory_db: str | None,
        launcher: bool,
    ) -> None:
        self.launcher = launcher
        self.memory_db = memory_db
        self.webview = webview
        self.factory = factory
        self.settings = settings
        self.state_dir = state_dir
        self.approval_timeout_s = approval_timeout_s
        self.debug = debug

    @property
    def geometry_path(self) -> Path:
        return self.state_dir / "window.json"

    @property
    def recent_path(self) -> Path:
        return self.state_dir / "recent.json"


def _run_in_project(context: _Context, project: Path) -> int | Path:
    """The window for one project folder, with its lock held while the window is open."""
    from cli.native.lock import ProjectAlreadyOpen, project_lock
    from cli.native.recent import remember
    from cli.native.server import start_server
    from cli.native.shell import WindowCloser, run_window
    from cli.native.state import load_geometry, lock_path_for
    from cli.serve.saved_chats import default_chat_folder

    try:
        with project_lock(lock_path_for(project, context.state_dir)):
            remember(context.recent_path, project)
            closer = WindowCloser()
            switch = _switch(context, closer)
            server = start_server(
                context.factory,
                approval_timeout_s=context.approval_timeout_s,
                on_quit=closer.request_close,
                on_attention=closer.ask_for_attention,
                chats=default_chat_folder(context.memory_db),
                projects=switch,
                settings=context.settings,
            )
            try:
                run_window(
                    context.webview,
                    start_url=server.start_url,
                    app_port=server.port,
                    geometry=load_geometry(context.geometry_path),
                    save_path=context.geometry_path,
                    debug=context.debug,
                    closer=closer,
                )
            finally:
                server.stop()
    except ProjectAlreadyOpen:
        log.warning("the project is open in another window")
        _cannot_start(
            context, f"Sophon is already open for {project}. Close its window first."
        )
        return 1
    return switch.chosen or 0


def _switch(context: _Context, closer: Any) -> ProjectSwitch:
    """The project menu of this window."""
    from cli.native.switch import ProjectSwitch

    return ProjectSwitch(
        context.state_dir,
        choose=lambda: _choose_folder(context.webview, closer.window),
        close=closer.request_close,
    )


def _run_from_launcher(context: _Context) -> int | Path:
    """A double-clicked app: the last project used, or a folder chosen in the window."""
    from cli.native.recent import load_recent
    from cli.native.switch import enter_project

    remembered = load_recent(context.recent_path)
    if remembered:
        enter_project(remembered[0])
        return _run_in_project(context, project_root_for(remembered[0]))
    return _ask_for_project(context)


def _ask_for_project(context: _Context) -> int | Path:
    """A hidden window; a folder dialog asks for the project, and the window appears after that."""
    from cli.native.lock import ProjectAlreadyOpen, project_lock
    from cli.native.recent import remember
    from cli.native.server import start_server
    from cli.native.shell import WindowCloser, run_window
    from cli.native.state import load_geometry, lock_path_for
    from cli.native.switch import enter_project
    from cli.serve.saved_chats import default_chat_folder

    closer = WindowCloser()
    switch = _switch(context, closer)
    with ExitStack() as held:
        server = start_server(
            context.factory,
            approval_timeout_s=context.approval_timeout_s,
            on_quit=closer.request_close,
            on_attention=closer.ask_for_attention,
            chats=default_chat_folder(context.memory_db),
            projects=switch,
            settings=context.settings,
        )
        try:

            def on_ready(window: Any) -> None:
                folder = _choose_folder(context.webview, window)
                if folder is None:
                    window.destroy()
                    return
                enter_project(folder)
                try:
                    held.enter_context(
                        project_lock(
                            lock_path_for(project_root_for(folder), context.state_dir)
                        )
                    )
                except ProjectAlreadyOpen:
                    _show_in(
                        window,
                        f"Sophon is already open for {folder}. Close its window first.",
                        server.blank_url,
                    )
                    return
                remember(context.recent_path, folder)
                window.load_url(server.start_url)
                window.show()

            run_window(
                context.webview,
                start_url=server.start_url,
                app_port=server.port,
                geometry=load_geometry(context.geometry_path),
                save_path=context.geometry_path,
                debug=context.debug,
                closer=closer,
                hidden=True,
                first_url=server.blank_url,  # the page starts a chat, which needs the project
                on_ready=on_ready,
            )
        finally:
            server.stop()
    return switch.chosen or 0


def _choose_folder(webview: Any, window: Any) -> Path | None:
    """Ask for a project folder with the system's dialog. None when the user cancels."""
    try:
        chosen = window.create_file_dialog(
            webview.FileDialog.FOLDER, directory=str(Path.home())
        )
    except (OSError, webview.errors.WebViewException):
        log.exception("the folder dialog failed")
        return None
    if not chosen:
        return None
    return Path(chosen[0]).resolve()


def _show_in(window: Any, message: str, address: str) -> None:
    """Show a startup problem in the app's own window, with the log path. address: one of our own;
    the window leaves any other, and would then load the app over the message."""
    from cli.native.errors import startup_error_html
    from cli.native.state import native_state_dir

    window.load_html(
        startup_error_html(message, native_state_dir() / "logs" / "app.log"),
        base_uri=address,
    )
    window.show()


def _log_to_file(path: Path) -> None:
    """A double-clicked app has no terminal: the log file is where errors go."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handler = logging.FileHandler(path, encoding="utf-8")
    handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    )
    logger = logging.getLogger("cli.native")
    if not any(
        isinstance(existing, logging.FileHandler) and existing.baseFilename == str(path)
        for existing in logger.handlers
    ):
        logger.addHandler(handler)
    logger.setLevel(logging.INFO)
