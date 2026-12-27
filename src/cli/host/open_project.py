"""The project a window or a served page works in: the folder it was opened on, not the sophon checkout."""

from __future__ import annotations

from pathlib import Path


def project_root_for(folder: Path) -> Path:
    """The repo that holds folder, so its rules and policy apply; the folder itself outside a repo."""
    from processing.text.context.rules import repo_root

    return repo_root(folder.resolve())


def policy_trusted(root: Path) -> bool:
    """Whether root's harness policy may grant anything: the sophon checkout itself, or a repo the
    human trusted with /rules trust. Any other repo's policy can only restrict."""
    from cli.rules_commands import is_trusted
    from utils.device.env_bootstrap import sophon_project_root

    return root.resolve() == sophon_project_root().resolve() or is_trusted(root)
