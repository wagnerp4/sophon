"""`/sandbox` verbs. Human-only: no tool reaches these."""

from __future__ import annotations

from harness.gate import Harness
from harness.sandbox_profile import parse_bindings, parse_profiles

USAGE = "usage: /sandbox [NAME | default | list | assign [ROUTE] NAME | persist]"


def sandbox_command(harness: Harness, arg: str) -> tuple[list[str], str]:
    """Run one /sandbox verb. Returns the lines to print and the profile name switched to, if any."""
    parts = arg.split()
    verb = parts[0].lower() if parts else ""
    if not verb:
        return [_status(harness), USAGE], ""
    if verb == "list":
        return _list(harness), ""
    if verb == "default":
        harness.sandbox_override = None
        return [
            "(session override cleared; bindings and the sandbox: default apply)",
            _status(harness),
        ], ""
    try:
        name = harness.set_sandbox(verb)
    except ValueError as exc:
        return [f"error: {exc}"], ""
    return [f"(sandbox = {name}; this session only, /sandbox persist keeps it)"], name


def _status(harness: Harness) -> str:
    resolution = harness.resolve_sandbox()
    route = harness.route or "(no model)"
    if resolution.profile is None:
        return f"sandbox: {resolution.error} [{resolution.source}] route={route}"
    profile = resolution.profile
    return f"sandbox: {profile.name} (mode {profile.mode}, backend {profile.backend}) [{resolution.source}] route={route}"


def _list(harness: Harness) -> list[str]:
    profiles, errors = parse_profiles(harness.policy.sandboxes)
    bindings, binding_errors = parse_bindings(harness.policy.assign)
    active = harness.resolve_sandbox().profile
    lines = ["profiles:"]
    for name, profile in sorted(
        profiles.items(), key=lambda item: (item[1].rank, item[0])
    ):
        mark = "*" if active is not None and active.name == name else " "
        detail = f"mode {profile.mode}, backend {profile.backend}"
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
    return lines
