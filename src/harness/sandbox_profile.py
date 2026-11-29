"""Named sandbox profiles. Pure functions, no I/O.

A profile is a named world for tool calls. The four old mode names stay valid as built-ins.
User profiles come from `sandboxes:` in harness.yaml and may not reuse a built-in name.
"""

from __future__ import annotations

from dataclasses import dataclass

BACKENDS = ("auto", "bwrap", "landlock", "vm", "full")
_KEYS = frozenset({"backend", "workspace", "description"})
# How far a profile keeps the host out of reach. A child never runs below its parent.
_RANK = {"full": 0, "workspace-write": 1, "read-only": 2, "vm": 3}


class ProfileError(ValueError):
    pass


@dataclass(frozen=True)
class SandboxProfile:
    name: str
    backend: str = "auto"
    workspace: str = "ro"  # ro | rw for confined backends
    description: str = ""

    @property
    def mode(self) -> str:
        """The shell runner's mode: full, vm, read-only or workspace-write."""
        if self.backend in ("full", "vm"):
            return self.backend
        return "workspace-write" if self.workspace == "rw" else "read-only"

    @property
    def rank(self) -> int:
        return _RANK[self.mode]


BUILTINS: dict[str, SandboxProfile] = {
    "full": SandboxProfile("full", "full", "rw", "no confinement"),
    "workspace-write": SandboxProfile(
        "workspace-write", "auto", "rw", "write inside the workspace only"
    ),
    "read-only": SandboxProfile("read-only", "auto", "ro", "no writes"),
    "vm": SandboxProfile("vm", "vm", "", "disposable QEMU VM"),
}
_ALIASES = {"readonly": "read-only", "workspace": "workspace-write", "qemu": "vm"}


def canonical_name(name: object) -> str:
    token = str(name or "").strip().lower().replace("_", "-")
    return _ALIASES.get(token, token)


def parse_profile(name: str, data: object) -> SandboxProfile:
    key = canonical_name(name)
    if not key:
        raise ProfileError("profile needs a name")
    if key in BUILTINS:
        raise ProfileError(f"{key!r} is a built-in profile and cannot be redefined")
    if not isinstance(data, dict):
        raise ProfileError(f"profile {key!r} must be a mapping")
    unknown = sorted(set(data) - _KEYS)
    if unknown:
        raise ProfileError(
            f"profile {key!r}: unknown keys {unknown} (allowed: {sorted(_KEYS)})"
        )
    backend = str(data.get("backend") or "auto").strip().lower()
    if backend not in BACKENDS:
        raise ProfileError(
            f"profile {key!r}: backend must be one of {', '.join(BACKENDS)}"
        )
    if backend in ("full", "vm"):
        if "workspace" in data:
            raise ProfileError(
                f"profile {key!r}: workspace has no effect with backend {backend}"
            )
        workspace = "rw" if backend == "full" else ""
    else:
        workspace = str(data.get("workspace") or "ro").strip().lower()
        if workspace not in ("ro", "rw"):
            raise ProfileError(f"profile {key!r}: workspace must be ro or rw")
    return SandboxProfile(key, backend, workspace, str(data.get("description") or ""))


def parse_profiles(raw: object) -> tuple[dict[str, SandboxProfile], dict[str, str]]:
    """Built-ins plus valid user profiles, and an error per invalid one.

    An invalid profile is not dropped silently: resolving to it fails, so its tools fail closed.
    """
    profiles = dict(BUILTINS)
    errors: dict[str, str] = {}
    for name, data in raw.items() if isinstance(raw, dict) else ():
        try:
            profile = parse_profile(str(name), data)
        except ProfileError as exc:
            errors[canonical_name(name)] = str(exc)
            continue
        profiles[profile.name] = profile
    return profiles, errors
