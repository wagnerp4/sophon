"""The skills of a chat for its message box: "/name and more" asks the model to follow one now."""

from __future__ import annotations

import re
from typing import Any

# A "/word" that starts a message. "/Users/me/a.pdf" is a path and no command.
COMMAND = re.compile(r"\s*/([A-Za-z0-9][A-Za-z0-9_-]*)(?=\s|$)")
MAX_SKILL_CHARS = 60_000
_MAX_ABOUT_CHARS = 200


class NoSkill(ValueError):
    """No skill has this name, or it cannot be used. The text says so to the user."""


def _catalog(state: Any) -> Any:
    """The skills as they are on the disk now. Those of a project count only when it is trusted."""
    from cli.rules_commands import project_skills_trusted

    catalog = getattr(state, "skill_catalog", None)
    if catalog is None:
        return None
    catalog.project_trusted = project_skills_trusted(catalog.project_root)
    return catalog.refresh()


def skills_of(state: Any) -> list[dict[str, str]]:
    """The name of each skill, and what it is for."""
    catalog = _catalog(state)
    return [
        {
            "name": entry.name,
            "about": " ".join(entry.description.split())[:_MAX_ABOUT_CHARS],
        }
        for entry in (catalog.entries if catalog is not None else ())
    ]


def skill_task(state: Any, name: str, rest: str) -> str:
    """The message that asks the model to follow a skill. rest: what the user wrote after its name.
    Raises NoSkill."""
    from cli.chat import prepare_user_message_text

    catalog = _catalog(state)
    entry = catalog.get(name) if catalog is not None else None
    if entry is None:
        raise NoSkill(
            f'There is no command or skill "/{name}" here. Type / to see what there is.'
        )
    body = entry.spec.body.strip()
    if len(body) > MAX_SKILL_CHARS:
        raise NoSkill(
            f'The skill "{entry.name}" is longer than {MAX_SKILL_CHARS} characters.'
        )
    rest = rest.strip()
    wrote = (
        prepare_user_message_text(state, rest)
        if rest
        else "(nothing more; ask if the skill needs to know something)"
    )
    return (
        f'Follow the skill "{entry.name}" for this message. Its files are in {entry.skill_dir}.\n\n'
        f"<skill>\n{body}\n</skill>\n\nWhat I want:\n{wrote}"
    )
