"""Take back the protected names a confined command created at the workspace root.

Landlock cannot tell a name apart, and bubblewrap alone binds the root writable, so a confined
command may create a new entry there. Most new entries are ordinary and stay. The names below are
read as code or policy by a later host command (`uv run` reads setup.py, git reads .git/hooks,
sophon reads .sophon), so a new one is removed when the command exits, before anything on the
host runs it. Only names that did not exist before the command are touched: a project's own
pyproject.toml stays editable, as it was before.
"""

from __future__ import annotations

import logging
import os
import shutil
from pathlib import Path

from integrations.shell.landlock import READONLY_NAMES, is_hidden_name

_log = logging.getLogger(__name__)

# Read by a host tool or a later host command as code or configuration. Kept to the names the
# common toolchains run on their own: a build or CI file, a Python or Node package file, an
# environment loader, a hook folder. Names not listed here are not protected.
RUNS_ON_HOST = frozenset(
    {
        "setup.py",
        "setup.cfg",
        "conftest.py",
        "sitecustomize.py",
        "usercustomize.py",
        "pyproject.toml",
        "uv.toml",
        "uv.lock",
        ".python-version",
        "tox.ini",
        "noxfile.py",
        "package.json",
        ".npmrc",
        "Makefile",
        "GNUmakefile",
        "justfile",
        ".envrc",
        ".husky",
        ".pre-commit-config.yaml",
        ".github",
        ".circleci",
        ".gitlab-ci.yml",
        ".travis.yml",
    }
)


def is_protected_root_name(name: str) -> bool:
    """Whether a confined command may not leave name behind at the workspace root."""
    return name in READONLY_NAMES or name in RUNS_ON_HOST or is_hidden_name(name)


def _top_level(workspace: Path) -> frozenset[str] | None:
    """The names at the workspace root now, or None when the folder cannot be listed."""
    try:
        return frozenset(os.listdir(workspace))
    except OSError:
        return None


def _clear(path: Path) -> None:
    """Remove what the command left at path: a folder with all it holds, or a file or link (not its target)."""
    if os.path.isdir(path) and not os.path.islink(path):
        shutil.rmtree(path)
    else:
        os.unlink(path)


class RootGuard:
    """The top-level names of a workspace, taken before one shell command."""

    def __init__(self, workspace: Path) -> None:
        self._workspace = Path(workspace)
        self._before = _top_level(self._workspace)

    def revert_changes(self) -> str:
        """Remove each protected name the command created at the root. "" when none was.

        The text names what was removed and what could not be, so the model knows why the file it
        wrote is not there. A removal that fails is reported, never raised: the command already ran.
        """
        after = _top_level(self._workspace)
        if self._before is None or after is None:
            return ""
        added = sorted(
            name for name in after - self._before if is_protected_root_name(name)
        )
        if not added:
            return ""
        removed: list[str] = []
        failed: list[str] = []
        for name in added:
            try:
                _clear(self._workspace / name)
            except OSError as exc:
                failed.append(f"{name} ({exc.strerror or type(exc).__name__})")
            else:
                removed.append(name)
        parts = []
        if removed:
            _log.warning(
                "confined command created protected root entries; removed: %s",
                ", ".join(removed),
            )
            parts.append(
                "new top-level entries removed because a confined command may not create them here: "
                + ", ".join(removed)
                + ". A name like this is run or read by the host later; the human can add it from the shell."
            )
        if failed:
            parts.append(
                "new top-level entries that could not be removed: " + "; ".join(failed)
            )
        return "\n".join(parts)
