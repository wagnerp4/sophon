"""Keeps a tool that is switched off from running, whoever or whatever approves it.

The model is only told about tools that are on, but it can name any tool, for example one it has seen
earlier in the chat. The switch is looked at here, before anyone is asked: an approval, an allow rule
or a mode answers "may it do this now", not "is this feature on".
"""

from __future__ import annotations

import os
from collections.abc import Callable
from typing import Any

_OFF = frozenset({"0", "false", "no", "off"})


def turned_off(setting: str) -> bool:
    """If the user switched it off in so many words. False when it is not set."""
    return os.environ.get(setting, "").strip().lower() in _OFF


def _zotero_tools() -> list[dict[str, Any]]:
    """Without a setting they are on while Zotero answers. One that is slow or closed is not
    switched off: the call itself then says what is wrong."""
    from integrations.zotero.tools import ZOTERO_TOOL_NAMES

    if turned_off("SOPHON_ZOTERO_TOOLS"):
        return []
    return [{"name": name} for name in ZOTERO_TOOL_NAMES]


def _families() -> list[tuple[frozenset[str], Callable[[], list[dict[str, Any]]], str]]:
    """The names of each group of tools, what lists those that are on, and the setting."""
    from cli.assist_tools import EDITOR_TOOL_NAMES, editor_chat_tools
    from harness.subagent.tools import SUBAGENT_TOOL_NAMES, subagent_chat_tools
    from integrations.arxiv.tools import ARXIV_TOOL_NAMES, arxiv_chat_tools
    from integrations.github import GITHUB_TOOL_NAMES, github_chat_tools
    from integrations.google.tools import GOOGLE_TOOL_NAMES, google_chat_tools
    from integrations.obsidian.tools import VAULT_TOOL_NAMES, obsidian_chat_tools
    from integrations.overleaf.tools import OVERLEAF_TOOL_NAMES, overleaf_chat_tools
    from integrations.shell.tools import SHELL_TOOL_NAMES, shell_chat_tools
    from integrations.shell.vm_tools import VM_TOOL_NAMES, vm_chat_tools
    from integrations.zotero.tools import ZOTERO_TOOL_NAMES
    from processing.text.memory.tools import MEMORY_TOOL_NAMES, memory_chat_tools
    from processing.text.skills import SKILL_TOOL_NAMES, skill_chat_tools

    return [
        (SHELL_TOOL_NAMES, shell_chat_tools, "SOPHON_SHELL_TOOLS"),
        (VM_TOOL_NAMES, vm_chat_tools, "SOPHON_SHELL_TOOLS"),
        (EDITOR_TOOL_NAMES, editor_chat_tools, "SOPHON_EDITOR_TOOLS"),
        (SUBAGENT_TOOL_NAMES, subagent_chat_tools, "SOPHON_SUBAGENT_TOOLS"),
        (MEMORY_TOOL_NAMES, memory_chat_tools, "SOPHON_MEMORY_TOOLS"),
        (SKILL_TOOL_NAMES, skill_chat_tools, "SOPHON_SKILL_TOOLS"),
        (GITHUB_TOOL_NAMES, github_chat_tools, "SOPHON_GITHUB_TOOLS"),
        (ARXIV_TOOL_NAMES, arxiv_chat_tools, "SOPHON_ARXIV_TOOLS"),
        (VAULT_TOOL_NAMES, obsidian_chat_tools, "SOPHON_OBSIDIAN_TOOLS"),
        (ZOTERO_TOOL_NAMES, _zotero_tools, "SOPHON_ZOTERO_TOOLS"),
        (
            OVERLEAF_TOOL_NAMES,
            overleaf_chat_tools,
            "SOPHON_OVERLEAF_TOOLS and a project",
        ),
        (
            GOOGLE_TOOL_NAMES,
            google_chat_tools,
            "SOPHON_GOOGLE_TOOLS and a signed-in account",
        ),
    ]


# These have a setting of their own, or need more than one.
_NEEDS = {
    "speak": "SOPHON_TTS_TOOL",
    "transcribe": "SOPHON_SST_TOOL",
    "web_search": "SOPHON_WEB_SEARCH_TOOLS",
    "bookmarks_tree": "an exported bookmarks file",
}


def switched_off(name: str, *, voice: dict[str, bool]) -> str | None:
    """What the model is told when it calls a tool of Sophon that is off. None: it is on, or it is
    not a tool of Sophon. voice: if speak and transcribe are on."""
    from harness.tools.registry import schema_name

    if name in voice:
        return None if voice[name] else _refusal(name, _NEEDS[name])
    for names, listed, needs in _families():
        if name in names:
            on = name in {schema_name(tool) for tool in listed()}
            return None if on else _refusal(name, _NEEDS.get(name, needs))
    return None


def _refusal(name: str, needs: str) -> str:
    return (
        f"error: {name} is switched off, so it did not run and nobody was asked. "
        f"No approval can change that, only the user's settings ({needs}). "
        "Do not call it again. Use a tool you have, or say what you cannot do without it."
    )
