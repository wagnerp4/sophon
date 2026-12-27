"""What the page may change about a chat: its model, its sandbox, and whether AGENTS.md is followed.

The page sends a name from a list that this module made, and the change goes through the functions
the terminal's /model, /sandbox and /rules use. A name that is not in the list changes nothing.
"""

from __future__ import annotations

import json
import os
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from cli.host.event_log import redact_text

LOCAL_BACKENDS = ("ollama", "lmstudio")
# The VM is left out: it has to be set up and started first, with /sandbox vm in the terminal.
_NOT_OFFERED = "vm"
_ACCESS_NOTES = {
    "full": "Commands now run with full access, without a sandbox.",
    "workspace-write": "Commands can now write only inside the project.",
    "read-only": "Commands can no longer write files.",
}


class ChangeRefused(Exception):
    """The change is not on offer. Nothing was changed; the text says why."""


class Choices:
    """What the user chose last, for the chats that start after it.

    The model is kept in a file, so the next start has it too. The sandbox is not: a file that a
    command could write must not widen what commands may do.
    """

    def __init__(self, path: Path | None = None) -> None:
        self._path = path
        self._lock = threading.Lock()
        self.access: str | None = None
        self.model = self._read()

    def _read(self) -> str | None:
        if self._path is None:
            return None
        try:
            value = json.loads(self._path.read_text(encoding="utf-8")[:10_000])
        except (OSError, ValueError, RecursionError):
            return None
        model = value.get("model") if isinstance(value, dict) else None
        return model if isinstance(model, str) else None

    def choose_model(self, model: str) -> None:
        self.model = model
        if self._path is None:
            return
        with self._lock:
            beside = self._path.with_name(f".{self._path.name}.{os.getpid()}.tmp")
            beside.write_text(json.dumps({"model": model}), encoding="utf-8")
            os.replace(beside, self._path)


def _models(state: Any) -> list[dict[str, Any]]:
    from backend.chat_resolve import list_server_models

    current = (str(state.backend_id), str(state.server_model or ""))
    # An API is only used after /energy api, so it is offered only when this chat is on it already.
    backends = [*LOCAL_BACKENDS, *({current[0]} - {*LOCAL_BACKENDS, "hf"})]
    found = []
    for backend in backends:
        try:
            names = list_server_models(backend, refresh=backend in LOCAL_BACKENDS)
        except (OSError, RuntimeError, ValueError):
            names = []  # that server is not running
        found += [(backend, name) for name in names if "embed" not in name.lower()]
    if current[1] and current not in found:
        found.insert(0, current)
    return [
        {"id": f"{backend}:{name}", "name": name, "backend": backend, "current": (backend, name) == current}
        for backend, name in found
    ]  # fmt: skip


def _access(state: Any) -> dict[str, Any]:
    from harness import ensure_harness
    from harness.sandbox_profile import parse_profiles

    harness = ensure_harness(state)
    resolution = harness.resolve_sandbox()
    active = resolution.profile.name if resolution.profile is not None else ""
    profiles, _errors = parse_profiles(harness.policy.sandboxes)
    return {
        "locked": resolution.locked_by is not None,
        "profiles": [
            {
                "name": name,
                "mode": profile.mode,
                "network": profile.net != "none",
                "current": name == active,
            }
            for name, profile in sorted(
                profiles.items(), key=lambda item: (-item[1].rank, item[0])
            )
            if profile.mode != _NOT_OFFERED or name == active
        ],
    }


def rules_state(state: Any, *, texts: bool = False) -> dict[str, Any]:
    """Whether the project has an AGENTS.md, whether it is followed, and with texts what it says."""
    from cli.rules_commands import rules_block

    block = rules_block(state)
    answer: dict[str, Any] = {
        "found": bool(block.files),
        "trusted": block.trusted,
        "enabled": bool(getattr(state, "rules_enabled", False)),
        "root": str(block.root),
    }
    if texts:
        answer["files"] = [
            {
                "path": str(item.path),
                "text": redact_text(item.text),
                "note": item.note,
            }
            for item in block.files
        ]
    return answer


def options(state: Any) -> dict[str, Any]:
    """Everything that can be chosen, with what is chosen now."""
    return {
        "models": _models(state),
        "access": _access(state),
        "rules": rules_state(state, texts=True),
    }


def set_model(state: Any, model: str) -> str:
    """Go on with another model. The chat stays, unlike with /model. Returns what to tell the user."""
    from cli.chat import switch_session_model

    offered = {item["id"]: item for item in _models(state)}
    if model not in offered:
        raise ChangeRefused("that model is not available now")
    if offered[model]["current"]:
        return ""
    messages = list(state.messages)
    said = _said(state, lambda: switch_session_model(state, model))
    if f"{state.backend_id}:{state.server_model}" != model:
        raise ChangeRefused(said or "the model could not be changed")
    state.messages = messages
    return f"The model is now {offered[model]['name']}."


def set_access(state: Any, name: str) -> str:
    """Run the commands of this chat in another sandbox. Returns what to tell the user."""
    from harness import ensure_harness

    offered = {item["name"]: item for item in _access(state)["profiles"]}
    if name not in offered:
        raise ChangeRefused("that access level is not on offer")
    if offered[name]["current"]:
        return ""
    harness = ensure_harness(state)
    try:
        harness.set_sandbox(name)
    except ValueError as exc:
        raise ChangeRefused(str(exc)) from exc
    harness.shell_override = None  # chosen on purpose, as with /sandbox NAME
    return _ACCESS_NOTES.get(name, f"Commands now run in the sandbox {name}.")


def set_trust(state: Any, root: str, trusted: bool) -> str:
    """Follow, or no longer follow, the AGENTS.md of the project whose text the user was shown."""
    from cli.rules_commands import rules_block, set_root_trust

    block = rules_block(state)
    if root != str(block.root):
        raise ChangeRefused("this chat works in another project now")
    if trusted == block.trusted:
        return ""
    if trusted and not block.files:
        raise ChangeRefused("this project has no AGENTS.md")
    error = set_root_trust(block.root, trusted)
    if error:
        raise ChangeRefused(error)
    if trusted:
        return "Sophon now follows this project's AGENTS.md."
    return "Sophon no longer follows this project's AGENTS.md."


def _said(state: Any, action: Callable[[], object]) -> str:
    """Run a terminal command's function and return what it would have printed."""
    from dataclasses import replace

    from cli.session_io import bound_io, session_io

    lines: list[str] = []
    with bound_io(replace(session_io(state), emit=lines.append)):
        action()
    return " ".join(lines)


def start_with(state: Any, choices: Choices) -> None:
    """Give a new chat what the user chose last, as far as it is still on offer."""
    for change, value in ((set_model, choices.model), (set_access, choices.access)):
        if value is None:
            continue
        try:
            change(state, value)
        except ChangeRefused:
            pass  # that model or sandbox is gone; the chat starts with the default


def change(state: Any, choices: Choices, kind: str, value: dict[str, Any]) -> str:
    """Make one change the page asked for. Raises ChangeRefused; returns what to tell the user."""
    if kind == "rules":
        root, trusted = value.get("root"), value.get("trusted")
        if not isinstance(root, str) or not isinstance(trusted, bool):
            raise ChangeRefused("root and trusted are needed")
        return set_trust(state, root, trusted)
    name = value.get("name")
    if not isinstance(name, str):
        raise ChangeRefused("name must be text")
    if kind == "model":
        note = set_model(state, name)
        try:
            choices.choose_model(name)
        except OSError as exc:
            return f"{note} It could not be kept for the next start: {exc.strerror}.".strip()
        return note
    note = set_access(state, name)
    choices.access = name
    return note
