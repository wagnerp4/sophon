"""Change the project of the app: offer the recent folders, then start again in the chosen one.

A new process, not a new page: settings, caches and the sandbox belong to one project, and nothing
of the last one may be left. The page can name only a folder from the list that this module made,
or ask for the system's folder dialog.
"""

from __future__ import annotations

import logging
import os
import subprocess
import sys
import threading
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from cli.host.open_project import project_root_for
from cli.native.lock import ProjectAlreadyOpen, project_lock
from cli.native.recent import load_recent
from cli.native.state import lock_path_for
from cli.serve.app import SwitchRefused

START_SNIPPET = (
    "import sys; sys.argv[0] = 'sophon-cli'; "
    "from sophon.cli.terminal import main; main()"
)

log = logging.getLogger(__name__)


class ProjectSwitch:
    """The projects on offer, and the folder that was chosen. Closing the window then starts it."""

    def __init__(
        self,
        state_dir: Path,
        *,
        choose: Callable[[], Path | None],
        close: Callable[[], None],
    ) -> None:
        self._state_dir = state_dir
        self._choose = choose
        self._close = close
        self._asking = threading.Lock()
        self.chosen: Path | None = None

    def options(self) -> dict[str, Any]:
        """The recent projects, the open one marked."""
        current = project_root_for(Path.cwd())
        projects = []
        for folder in load_recent(self._state_dir / "recent.json"):
            is_current = project_root_for(folder) == current
            projects.append(
                {
                    "path": str(folder),
                    "name": folder.name or str(folder),
                    "current": is_current,
                }
            )
        return {"projects": projects}

    def open_recent(self, path: str) -> bool:
        """Go to a folder from the list. False when it is open here already."""
        for folder in load_recent(self._state_dir / "recent.json"):
            if str(folder) == path:
                return self._go(folder)
        raise SwitchRefused("this folder is not in the list of recent projects")

    def open_chosen(self) -> bool:
        """Ask with the system's folder dialog. False when the user cancels or picks the open one."""
        if not self._asking.acquire(blocking=False):
            raise SwitchRefused("the folder dialog is open already")
        try:
            folder = self._choose()
        finally:
            self._asking.release()
        return folder is not None and self._go(folder)

    def _go(self, folder: Path) -> bool:
        target = project_root_for(folder)
        if target == project_root_for(Path.cwd()):
            return False
        try:
            with project_lock(lock_path_for(target, self._state_dir)):
                pass
        except ProjectAlreadyOpen as exc:
            raise SwitchRefused(
                f"{folder.name} is open in another Sophon window"
            ) from exc
        self.chosen = folder
        self._close()
        return True


def start_command(
    folder: Path, *, approval_timeout_s: float, debug: bool, chat_argv: list[str]
) -> list[str]:
    """The command that opens the app in this folder with the options of this run.

    -P keeps Python from importing modules out of the folder it stands in, which is a project.
    """
    return [
        sys.executable,
        "-P",
        "-c",
        START_SNIPPET,
        "app",
        "--project",
        str(folder),
        "--approval-timeout",
        str(approval_timeout_s),
        *(["--debug"] if debug else []),
        "--",
        *chat_argv,
    ]


def start_again(command: list[str], env: Mapping[str, str]) -> int:
    """Replace this process with the command. On Windows, start it and let this process end."""
    log.info("opening another project")
    if os.name == "nt":
        subprocess.Popen(command, env=dict(env))  # it outlives this process on purpose
        return 0
    sys.stdout.flush()
    sys.stderr.flush()
    os.execve(command[0], command, dict(env))


def enter_project(folder: Path) -> None:
    """Make this folder the working folder, and keep Python from importing modules out of it."""
    sys.path[:] = [entry for entry in sys.path if entry not in ("", ".")]
    os.chdir(folder)
