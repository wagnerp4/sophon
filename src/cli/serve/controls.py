"""What the page may change about a chat: its model, its sandbox, and whether AGENTS.md is followed.

The page sends a name from a list that this module made, and the change goes through the functions
the terminal's /model, /sandbox and /rules use. A name that is not in the list changes nothing.
"""

from __future__ import annotations

import json
import math
import os
import threading
from collections.abc import Callable
from dataclasses import asdict
from http.client import HTTPException
from pathlib import Path
from typing import Any

from backend.model_tuning import Tuning, abilities, parse_tuning, tuning_of
from cli.host.event_log import redact_text

LOCAL_BACKENDS = ("ollama", "lmstudio")
_MAX_FILE_CHARS = 200_000
_MAX_TUNED = 50
_MAX_NAME_CHARS = 200
# What asking a model server can raise when it is off, or when another program answers there.
_NO_MODELS = (
    OSError,
    RuntimeError,
    ValueError,
    TypeError,
    AttributeError,
    LookupError,
    HTTPException,
)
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

    The model, its context size and its thinking are kept in a file, so the next start has them
    too. The sandbox is not: a file that a command could write must not widen what commands may
    do. A cloud model is not either: a chat goes to the cloud only when the user says so in it.
    """

    def __init__(self, path: Path | None = None, *, keep: bool = True) -> None:
        """keep: False takes the model from the file, but a choice in one chat stays in that chat."""
        self._path = path
        self._keep = keep
        self._lock = threading.Lock()
        self.access: str | None = None
        self.model, self.tuning = self._read()
        self._kept = self.model is not None  # read from the file, not chosen since

    def _read(self) -> tuple[str | None, dict[str, Tuning]]:
        if self._path is None:
            return None, {}
        try:
            value = json.loads(self._path.read_text(encoding="utf-8")[:_MAX_FILE_CHARS])
        except (OSError, ValueError, RecursionError):
            return None, {}
        value = value if isinstance(value, dict) else {}
        model, tuning = value.get("model"), value.get("tuning")
        chosen = {
            name: parse_tuning(item)
            for name, item in (tuning.items() if isinstance(tuning, dict) else ())
        }
        return model if isinstance(model, str) and len(model) <= _MAX_NAME_CHARS else None, {
            name: item
            for name, item in chosen.items()
            if item != Tuning() and len(name) <= _MAX_NAME_CHARS
        }

    def model_for(self, *writable: Path | None) -> str | None:
        """The model to start with. A model can have a sandbox of its own, so a file in one of
        these folders, where commands can write, does not choose one. None: such a folder is not
        known, so the file does not count either."""
        path = self._path.resolve() if self._kept and self._path else None
        if path and any(
            folder is None or path.is_relative_to(folder.resolve())
            for folder in writable
        ):
            return None
        return self.model

    def forget_kept(self) -> None:
        """The command line names a model, which wins over the one in the file."""
        self.model, self._kept = None, False

    def choose_access(self, name: str) -> None:
        if self._keep:
            self.access = name

    def choose_model(self, model: str) -> None:
        if not self._keep:
            return
        self.model, self._kept = model, False
        self._write(model=model)

    def choose_tuning(self, model: str, tuning: Tuning) -> None:
        if not self._keep:
            return
        self.tuning = _with(self.tuning, model, tuning)
        self._write(tuned=(model, tuning))

    def _write(
        self, *, model: str | None = None, tuned: tuple[str, Tuning] | None = None
    ) -> None:
        """Change one choice in the file. The others stay as they are there: this run can use
        another model than the kept one, and a second Sophon can have chosen something since."""
        if self._path is None:
            return
        with self._lock:
            kept_model, kept = self._read()
            if tuned is not None:
                kept = _with(kept, *tuned)
            value: dict[str, Any] = {"tuning": {name: asdict(item) for name, item in kept.items()}}
            if model or kept_model:
                value["model"] = model or kept_model
            self._path.parent.mkdir(parents=True, exist_ok=True)
            beside = self._path.with_name(f".{self._path.name}.{os.getpid()}.tmp")
            beside.write_text(json.dumps(value), encoding="utf-8")
            os.replace(beside, self._path)


def _with(kept: dict[str, Tuning], model: str, tuning: Tuning) -> dict[str, Tuning]:
    """The choices with this one as the newest. The oldest go, so the file stays short enough."""
    others = [(name, item) for name, item in kept.items() if name != model]
    chosen = [(model, tuning)] if tuning != Tuning() and len(model) <= _MAX_NAME_CHARS else []
    return dict([*others, *chosen][-_MAX_TUNED:])


def _offered(backend: str, name: str) -> bool:
    """Ollama can also list models that run in its cloud; those are no local choice."""
    in_cloud = backend == "ollama" and name.lower().endswith(("-cloud", ":cloud"))
    return "embed" not in name.lower() and not in_cloud


def _models(state: Any) -> list[dict[str, Any]]:
    from backend.chat_resolve import list_server_models, provider_api_key
    from backend.energy.regime import API_BACKENDS

    current = (str(state.backend_id), str(state.server_model or ""))
    in_cloud = [name for name in API_BACKENDS if name == current[0] or provider_api_key(name)]
    backends = [*LOCAL_BACKENDS, *in_cloud]
    found = []
    for backend in backends:
        try:
            names = list_server_models(backend, refresh=backend in LOCAL_BACKENDS)
            if not names and backend in in_cloud:  # its list was never fetched
                names = list_server_models(backend, refresh=True)
        except _NO_MODELS:
            names = []  # that server is not running, or it is something else
        found += [
            (backend, str(name)) for name in names if _offered(backend, str(name))
        ]
    if current[1] and current not in found:
        found.insert(0, current)
    return [
        {
            "id": f"{backend}:{name}",
            "name": name,
            "backend": backend,
            "current": (backend, name) == current,
            # The user must say yes once per chat before anything goes to a provider.
            "asks": backend in in_cloud and backend != current[0],
        }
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
        read = rules_block(state, as_trusted=True)
        answer["limit"] = block.cap if read.omitted or read.cap_too_small else None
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
    from backend.chat_resolve import provider_api_key
    from backend.energy.regime import API_BACKENDS, ensure_energy
    from cli.tuning_commands import tuning_options

    daily = ensure_energy(state).daily_usd
    return {
        "models": _models(state),
        "no_key": [name for name in API_BACKENDS if not provider_api_key(name)],
        "daily_usd": daily if math.isfinite(daily) else 0,
        **tuning_options(state),
        "access": _access(state),
        "rules": rules_state(state, texts=True),
    }


def set_model(state: Any, model: str, *, cloud: bool = False) -> str:
    """Go on with another model. The chat stays, unlike with /model. Returns what to tell the user.

    A refusal leaves the chat on the model it had. cloud: the user agreed that this chat goes to
    the provider of the model."""
    from harness import ensure_harness

    offered = {item["id"]: item for item in _models(state)}
    if model not in offered:
        raise ChangeRefused("that model is not available now")
    if offered[model]["current"]:
        return ""
    if offered[model]["asks"] and not cloud:
        raise ChangeRefused("a cloud model needs your yes first")
    same = [item for item in offered if item.lower() == model.lower()]
    if same[0] != model:  # the switch takes the first name that differs only in case
        raise ChangeRefused("another model has the same name in other letters")
    before = _model_of(state)
    messages = list(state.messages)
    try:
        said = _switch_model(state, model)
        if _model_of(state) != model:
            if before in offered:
                _switch_model(state, before)
            raise ChangeRefused(said or "the model could not be changed")
    finally:
        state.messages = messages
        ensure_harness(state)  # the project can give each model its own sandbox
    return f"The model is now {offered[model]['name']}."


def _model_of(state: Any) -> str:
    return f"{state.backend_id}:{state.server_model or ''}"


def _switch_model(state: Any, model: str) -> str:
    """The switch of /model. To and from the cloud it is the one of /energy, which keeps count."""
    from backend.energy.regime import is_api_backend
    from cli.chat import (
        SessionStats,
        _unload_model_weights,
        apply_energy_backend,
        switch_session_model,
    )

    backend, _, name = model.partition(":")
    if is_api_backend(backend) or is_api_backend(state.backend_id):
        from_hf = state.backend_id == "hf"
        said = _said(state, lambda: apply_energy_backend(state, backend, name))
        if from_hf and state.backend_id != "hf":
            # No menu leads back to those weights, and their window is not the new model's.
            _unload_model_weights(state)
            state.meta = state.preset_key = None
            state.stats = SessionStats(max_position_embeddings=None)
        return said
    return _said(state, lambda: switch_session_model(state, model))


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
    active = harness.resolve_sandbox().profile
    if active is None or active.name != name:
        held = active.name if active is not None else "none, so they cannot run"
        return f"Your own Sophon settings hold commands to a stricter sandbox: {held}."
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
    if trusted and not getattr(state, "rules_enabled", False):
        return "This project's AGENTS.md is trusted, but rules are turned off (SOPHON_RULES)."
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


def start_with(state: Any, choices: Choices, named: str | None = None) -> str:
    """Give a new chat what the user chose last, as far as it is still on offer. named: the model
    that the command line asks for. Never raises ChangeRefused; returns what the user must know."""
    from harness import ensure_harness

    ensure_harness(state)
    state.tuning = dict(choices.tuning)
    model = choices.model_for(*command_folders(state))
    wanted = named if model is None and state.backend_id in LOCAL_BACKENDS else None
    if wanted:
        prefixed = wanted.startswith(tuple(f"{backend}:" for backend in LOCAL_BACKENDS))
        model = wanted if prefixed else f"{state.backend_id}:{wanted}"
    note = ""
    if model is not None:
        try:
            set_model(state, model)
        except ChangeRefused:  # that model is gone; the chat starts with the default
            if wanted:
                note = f"The model {wanted} is not available. This chat uses {state.server_model}."
    return f"{note} {_start_access(state, choices)}".strip()


def _start_access(state: Any, choices: Choices) -> str:
    """Give a new chat the sandbox chosen last. A sandbox that the project locks to the model still
    wins, and the choice applies once the model changes. When the chosen one is gone, commands only
    read, or do not run: a choice must not turn into wider access without a word."""
    from harness import ensure_harness
    from harness.sandbox_profile import parse_profiles

    if choices.access is None:
        return ""
    harness = ensure_harness(state)
    profiles, _errors = parse_profiles(harness.policy.sandboxes)
    if choices.access in profiles:
        harness.sandbox_override = choices.access
        return ""
    # A name that is no valid sandbox resolves to none, and then no command runs.
    harness.sandbox_override = "read-only"
    does = "only read files" if "read-only" in profiles else "not run"
    return f"The sandbox {choices.access} is gone, so commands can {does}."


def command_folders(state: Any) -> tuple[Path | None, ...]:
    """Where commands can write. None: the project names a folder that cannot be."""
    from harness import ensure_harness

    try:
        workspace = ensure_harness(state).workspace_path()
    except (OSError, RuntimeError, ValueError):
        workspace = None
    return Path(state.project_root), workspace


def _kept(note: str, keep: Callable[[], None]) -> str:
    try:
        keep()
    except OSError as exc:
        return f"{note} It could not be kept for the next start: {exc.strerror}.".strip()
    return note


def tuning_facts(state: Any, known: dict[str, Any]) -> dict[str, Any]:
    """What the page shows about the model's context and thinking without a menu open. known: what
    the models offer, as far as it was asked; that is asked once, because the facts are read often."""
    from cli.context_window import context_window
    from cli.tuning_commands import keep_offered

    model = _model_of(state)
    offered = known.get(model)
    if offered is None:
        offered = abilities(str(state.backend_id), str(state.server_model or ""))
        if offered.answered:
            known[model] = offered
    keep_offered(state, model, offered)
    chosen = tuning_of(state)
    window, window_known = context_window(state)
    return {
        "context": {
            "offered": offered.max_context is not None,
            "tokens": chosen.context_tokens,
            "window": window,
            "window_known": window_known,
        },
        "reasoning": {
            "offered": bool(offered.reasoning),
            "name": chosen.reasoning or offered.default_reasoning,
        },
    }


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
        note = set_model(state, name, cloud=value.get("cloud") is True)
        if not name.startswith(tuple(f"{backend}:" for backend in LOCAL_BACKENDS)):
            return note
        return _kept(note, lambda: choices.choose_model(name))
    if kind in ("context", "reasoning"):
        from cli.tuning_commands import set_context, set_reasoning

        try:
            note = (set_context if kind == "context" else set_reasoning)(state, name)
        except ValueError as exc:
            raise ChangeRefused(str(exc)) from exc
        return _kept(note, lambda: choices.choose_tuning(_model_of(state), tuning_of(state)))
    note = set_access(state, name)
    choices.choose_access(name)
    return note
