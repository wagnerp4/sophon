"""`/sandbox` verbs. Human-only: no tool reaches these."""

from __future__ import annotations

import os
from typing import Any

import yaml

from harness.gate import Harness
from harness.policy import PolicyUnusable, harness_local_path, read_policy_mapping
from harness.sandbox_profile import (
    Binding,
    canonical_name,
    literal_pattern,
    parse_bindings,
    parse_profiles,
)

USAGE = "usage: /sandbox [NAME | default | list | assign [ROUTE] NAME | persist | enter [NAME] | leave]"


def sandbox_command(harness: Harness, arg: str) -> tuple[list[str], str]:
    """Run one /sandbox verb. Returns the lines to print and the profile name switched to, if any."""
    parts = arg.split()
    verb = parts[0].lower() if parts else ""
    if not verb:
        return [_status(harness), USAGE], ""
    if verb == "list":
        return _list(harness), ""
    if verb == "assign":
        return _assign(harness, parts[1:]), ""
    if verb == "persist":
        return _persist(harness), ""
    if verb == "default":
        harness.sandbox_override = harness.shell_override = None
        return [
            "(session override cleared; bindings and the sandbox: default apply)",
            _status(harness),
        ], ""
    try:
        name = harness.set_sandbox(verb)
    except ValueError as exc:
        return [f"error: {exc}"], ""
    harness.shell_override = None  # chosen on purpose: /sandbox leave keeps it
    return [f"(sandbox = {name}; this session only, /sandbox persist keeps it)"], name


def _status(harness: Harness) -> str:
    resolution = harness.resolve_sandbox()
    route = harness.route or "(no model)"
    if resolution.profile is None:
        return f"sandbox: {resolution.error} [{resolution.source}] route={route}"
    profile = resolution.profile
    return f"sandbox: {profile.name} (mode {profile.mode}, backend {profile.shell_backend}) [{resolution.source}] route={route}"


def _list(harness: Harness) -> list[str]:
    profiles, errors = parse_profiles(harness.policy.sandboxes)
    bindings, binding_errors = parse_bindings(harness.policy.assign)
    active = harness.resolve_sandbox().profile
    lines = ["profiles:"]
    for name, profile in sorted(
        profiles.items(), key=lambda item: (item[1].rank, item[0])
    ):
        mark = "*" if active is not None and active.name == name else " "
        detail = f"mode {profile.mode}, backend {profile.shell_backend}"
        lines.append(
            f" {mark} {name:16s} {detail}{'  ' + profile.description if profile.description else ''}"
        )
    lines += [
        f"   {name:16s} INVALID: {reason}" for name, reason in sorted(errors.items())
    ]
    lines.append("bindings (first match wins, locked first):")
    rows = [(b, "session") for b in harness.session_bindings] + [
        (b, "yaml") for b in bindings
    ]
    for binding, origin in rows:
        lock = " locked" if binding.lock else ""
        lines.append(
            f"   {binding.kind}={binding.pattern} -> {binding.sandbox}{lock} ({origin})"
        )
    if not rows:
        lines.append("   (none)")
    lines += [f"   INVALID: {reason}" for reason in binding_errors]
    if harness.policy.sandbox_errors or binding_errors:
        lines.append("no tool runs until these are fixed:")
        lines += [f"   INVALID: {reason}" for reason in harness.policy.sandbox_errors]
    return lines


def _assign(harness: Harness, args: list[str]) -> list[str]:
    if len(args) not in (1, 2):
        return [USAGE]
    route, name = (args[0], args[1]) if len(args) == 2 else (harness.route, args[0])
    name = canonical_name(name)
    profiles, errors = parse_profiles(harness.policy.sandboxes)
    if name not in profiles:
        return [f"error: {errors.get(name) or f'unknown sandbox profile {name!r}'}"]
    if not route:
        return ["error: no model route yet; name one: /sandbox assign hf:* NAME"]
    # The current route as typed: no glob, so Qwen[8B] binds that model and no other.
    binding = Binding(
        "model", literal_pattern(route) if len(args) == 1 else route, name
    )
    harness.session_bindings.insert(0, binding)
    lines = [f"(model={route} -> {name} for this session; /sandbox persist keeps it)"]
    if harness.sandbox_override and binding.matches(harness.route, harness.agent_type):
        lines.append(
            f"note: the session override {harness.sandbox_override!r} still wins; /sandbox default clears it"
        )
    return [*lines, _status(harness)]


def _persist(harness: Harness) -> list[str]:
    path = harness_local_path(harness.project_root)
    try:
        data: dict[str, Any] = read_policy_mapping(path) or {}
    except PolicyUnusable as exc:
        return [
            f"error: cannot persist: {path.name}: {exc}. Fix or remove it, then /permissions reload"
        ]
    if "assign" in data and not isinstance(data["assign"], list):
        return [
            f"error: cannot persist: assign: in {path.name} is not a list. Fix it first"
        ]
    written: list[str] = []
    # Inside /sandbox enter NAME the override is the temporary one: neither written nor cleared.
    own = harness.sandbox_override != harness.shell_override
    if harness.sandbox_override and own:
        data["sandbox"] = harness.sandbox_override
        written.append(f"sandbox: {harness.sandbox_override}")
    rows = [
        {"model": b.pattern, "sandbox": b.sandbox} for b in harness.session_bindings
    ]
    if rows:
        existing = data.get("assign") if isinstance(data.get("assign"), list) else []
        data["assign"] = rows + [row for row in existing if row not in rows]
        written += [f"assign: model={row['model']} -> {row['sandbox']}" for row in rows]
    if not written:
        return ["(nothing to persist: no session override or session binding)"]
    # read_policy_mapping succeeded, so the file is absent or a small readable regular file.
    old = path.read_text(encoding="utf-8") if path.exists() else ""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        yaml.safe_dump(data, sort_keys=False, allow_unicode=True), encoding="utf-8"
    )
    harness.reload()
    if own:
        harness.sandbox_override = None
    harness.session_bindings.clear()
    lost = any(
        line.lstrip().startswith("#") or " #" in line for line in old.splitlines()
    )
    note = [f"  (the comments in {path.name} were not kept)"] if lost else []
    return [f"(wrote {path})", *(f"  {line}" for line in written), *note]


def enter_shell(state: object, harness: Harness, name: str) -> tuple[list[str], object]:
    """Shell mode inside a sandbox: what the human types runs where the model's shell_exec runs.

    A NAME applies only until leave_shell, which restores the previous session override.
    """
    previous = harness.sandbox_override
    if name:
        try:
            harness.set_sandbox(name)
        except ValueError as exc:
            return [f"error: {exc}"], None
    profile = harness.sandbox_profile
    if profile is None:
        harness.sandbox_override = previous
        return [harness.resolve_sandbox().error], None
    if name:
        harness.shell_override = harness.sandbox_override
    if not getattr(state, "sandbox_shell_previous", (False, None))[0]:
        state.sandbox_shell_previous = (True, previous)
        state.sandbox_shell_env = os.environ.get("SOPHON_SHELL_TOOLS")
    os.environ["SOPHON_SHELL_TOOLS"] = "1"  # the model gets shell tools while inside
    state.shell_mode = True
    return [
        f"(in sandbox {profile.name}: what you type runs inside it. /sandbox leave or ! returns to chat)"
    ], profile


def leave_shell(state: object, harness: Harness) -> list[str]:
    state.shell_mode = False
    entered, previous = getattr(state, "sandbox_shell_previous", (False, None))
    state.sandbox_shell_previous = (False, None)
    if not entered:
        return ["(shell mode off)"]
    if (
        harness.shell_override is not None
        and harness.sandbox_override == harness.shell_override
    ):
        harness.sandbox_override = previous  # not when the human picked a sandbox since
    harness.shell_override = None
    env = getattr(state, "sandbox_shell_env", None)
    if env is None:
        os.environ.pop("SOPHON_SHELL_TOOLS", None)
    else:
        os.environ["SOPHON_SHELL_TOOLS"] = env
    profile = harness.sandbox_profile
    return [
        f"(left the sandbox; sbx={profile.name if profile is not None else 'invalid'})"
    ]
