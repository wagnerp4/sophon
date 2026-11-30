"""Named sandbox profiles. Pure functions, no I/O.

A profile is a named world for tool calls. The four old mode names stay valid as built-ins.
User profiles come from `sandboxes:` in harness.yaml and may not reuse a built-in name.
"""

from __future__ import annotations

import fnmatch
import re
from dataclasses import dataclass

BACKENDS = ("auto", "bwrap", "landlock", "vm", "full")
_KEYS = frozenset(
    {
        "backend",
        "workspace",
        "description",
        "tools",
        "net",
        "allow",
        "credentials",
        "limits",
        "vm",
        "image",
        "display",
    }
)
_CREDENTIAL_KEYS = frozenset({"host", "env", "header", "scheme", "user"})
_HOST_NAME = re.compile(r"^[a-z0-9.-]+$")
_HEADER_NAME = re.compile(r"^[A-Za-z0-9-]+$")
_ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_HOST_PATTERN = re.compile(r"^[a-z0-9*.-]+$")
_LIMIT_KEYS = {
    "timeout_s": 3600,
    "mem_mb": 65536,
    "cpus": 64,
    "disk_gb": 500,
}  # upper bounds
_VM_ONLY_LIMITS = ("mem_mb", "cpus", "disk_gb")
_VM_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,30}$")
VM_IMAGES = ("ubuntu", "debian")
# Tools that leave the machine. Zotero and Obsidian talk to localhost and are not listed.
NETWORK_TOOLS = (
    "web_search",
    "gmail_*",
    "drive_*",
    "arxiv_*",
    "github_*",
    "overleaf_*",
)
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
    tools: tuple[str, ...] = ()  # glob allow-list of tool names; empty means every tool
    net: str = "full"  # none drops the tool packs that reach the network, and cuts a VM's egress
    allow: tuple[
        str, ...
    ] = ()  # net: allowlist. Host names and globs the VM may reach through the proxy
    # Hosts whose credential the proxy adds, so it never enters the guest: (host, header, scheme, user, env name)
    credentials: tuple[tuple[str, str, str, str, str], ...] = ()
    timeout_s: int | None = None  # per command, every backend
    mem_mb: int | None = None  # vm only
    cpus: int | None = None  # vm only
    disk_gb: int | None = None  # vm only; grows an existing disk, never shrinks it
    vm: str = (
        ""  # which VM. Empty is the shared default VM, a name gets a machine of its own
    )
    image: str = "ubuntu"  # guest image for a VM that does not exist yet
    display: bool = False  # virtual GPU and pointer, for desktop work and screenshots

    @property
    def mode(self) -> str:
        """The shell runner's mode: full, vm, read-only or workspace-write."""
        if self.backend in ("full", "vm"):
            return self.backend
        return "workspace-write" if self.workspace == "rw" else "read-only"

    @property
    def rank(self) -> int:
        return _RANK[self.mode]

    @property
    def routes_text(self) -> str:
        """The credential routes as the proxy reads them, one tab-separated line each."""
        return "".join("\t".join(route) + "\n" for route in self.credentials)

    @property
    def net_spec(self) -> str:
        """What a VM of this profile must have been booted with: the allow-list, then the routes."""
        if self.net != "allowlist":
            return ""
        return ",".join(self.allow) + (
            "\n" + self.routes_text if self.credentials else ""
        )

    def allows_tool(self, name: str) -> bool:
        if self.net != "full" and is_network_tool(name):
            return False  # they run on the host, where neither none nor a VM's allow-list would hold them
        if name.startswith("vm_") and self.mode != "vm":
            return False  # a VM's screen, keyboard and checkpoints exist only in a vm profile
        return not self.tools or any(
            fnmatch.fnmatchcase(name, pattern) for pattern in self.tools
        )


def is_network_tool(name: str) -> bool:
    return any(fnmatch.fnmatchcase(name, pattern) for pattern in NETWORK_TOOLS)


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
    tools = data.get("tools", [])
    if not isinstance(tools, list) or not all(
        isinstance(item, str) and item.strip() for item in tools
    ):
        raise ProfileError(f"profile {key!r}: tools must be a list of tool name globs")
    net = str(data.get("net") or "full").strip().lower()
    if net == "engine":
        raise ProfileError(
            f"profile {key!r}: net: engine needs the local engine (engine.md step 9); use none or full"
        )
    if net not in ("none", "full", "allowlist"):
        raise ProfileError(f"profile {key!r}: net must be none, full or allowlist")
    allow = _parse_allow(key, backend, net, data.get("allow"))
    credentials = _parse_credentials(key, allow, data.get("credentials"))
    limits = _parse_limits(key, backend, data.get("limits", {}))
    description = str(data.get("description") or "")
    machine = _parse_machine(key, backend, data)
    return SandboxProfile(
        key, backend, workspace, description, tuple(item.strip() for item in tools), net, allow, credentials,
        **limits, **machine,
    )  # fmt: skip


def _parse_allow(key: str, backend: str, net: str, raw: object) -> tuple[str, ...]:
    if net != "allowlist":
        if raw is not None:
            raise ProfileError(f"profile {key!r}: allow needs net: allowlist")
        return ()
    if backend != "vm":
        # Only a VM's traffic can be put behind the proxy so far. bwrap and Landlock cut the network whole.
        raise ProfileError(f"profile {key!r}: net: allowlist needs backend vm")
    hosts = [str(item).strip().lower() for item in raw] if isinstance(raw, list) else []
    if not hosts or not all(_HOST_PATTERN.match(host) for host in hosts):
        raise ProfileError(
            f"profile {key!r}: allow must list host names or globs such as '*.debian.org'"
        )
    return tuple(hosts)


def _parse_machine(key: str, backend: str, data: dict) -> dict[str, object]:
    given = [name for name in ("vm", "image", "display") if name in data]
    if given and backend != "vm":
        raise ProfileError(f"profile {key!r}: {', '.join(given)} need backend vm")
    vm = str(data.get("vm") or "").strip()
    if vm and not _VM_NAME.match(vm):
        raise ProfileError(
            f"profile {key!r}: vm must be lowercase letters, digits and hyphens"
        )
    image = str(data.get("image") or "ubuntu").strip().lower()
    if image not in VM_IMAGES:
        raise ProfileError(
            f"profile {key!r}: image must be one of {', '.join(VM_IMAGES)}"
        )
    display = data.get("display", False)
    if not isinstance(display, bool):
        raise ProfileError(f"profile {key!r}: display must be true or false")
    return {"vm": vm, "image": image, "display": display}


def _parse_credentials(
    key: str, allow: tuple[str, ...], raw: object
) -> tuple[tuple[str, str, str, str, str], ...]:
    """credentials: [{host, env, header?, scheme?, user?}]. The value stays in the host's .env."""
    if raw is None:
        return ()
    if not allow:
        raise ProfileError(f"profile {key!r}: credentials need net: allowlist")
    if not isinstance(raw, list) or not all(isinstance(item, dict) for item in raw):
        raise ProfileError(
            f"profile {key!r}: credentials must be a list of mappings with host and env"
        )
    routes: list[tuple[str, str, str, str, str]] = []
    for item in raw:
        unknown = sorted(set(item) - _CREDENTIAL_KEYS)
        host = str(item.get("host") or "").strip().lower()
        env = str(item.get("env") or "").strip()
        header = str(item.get("header") or "Authorization").strip()
        scheme = (
            str(
                item.get("scheme")
                or ("bearer" if header.lower() == "authorization" else "raw")
            )
            .strip()
            .lower()
        )
        user = str(
            item.get("user") or ("x-access-token" if scheme == "basic" else "")
        ).strip()
        if (
            unknown
            or not _HOST_NAME.match(host)
            or not _ENV_NAME.match(env)
            or not _HEADER_NAME.match(header)
        ):
            raise ProfileError(
                f"profile {key!r}: a credential needs host (one exact name) and env (a variable name)"
            )
        if (
            scheme not in ("bearer", "basic", "raw")
            or "\t" in user
            or any(route[0] == host for route in routes)
        ):
            raise ProfileError(
                f"profile {key!r}: credential for {host}: scheme is bearer, basic or raw, one entry per host"
            )
        if not any(fnmatch.fnmatchcase(host, pattern) for pattern in allow):
            raise ProfileError(
                f"profile {key!r}: credential host {host} is not on the allow list"
            )
        routes.append((host, header, scheme, user, env))
    return tuple(routes)


def _parse_limits(key: str, backend: str, raw: object) -> dict[str, int]:
    if not isinstance(raw, dict):
        raise ProfileError(f"profile {key!r}: limits must be a mapping")
    unknown = sorted(set(raw) - set(_LIMIT_KEYS))
    if unknown:
        raise ProfileError(
            f"profile {key!r}: unknown limits {unknown} (allowed: {sorted(_LIMIT_KEYS)})"
        )
    out: dict[str, int] = {}
    for name, value in raw.items():
        if (
            isinstance(value, bool)
            or not isinstance(value, int)
            or not 0 < value <= _LIMIT_KEYS[name]
        ):
            raise ProfileError(
                f"profile {key!r}: limits.{name} must be an integer in 1..{_LIMIT_KEYS[name]}"
            )
        if name in _VM_ONLY_LIMITS and backend != "vm":
            raise ProfileError(f"profile {key!r}: limits.{name} needs backend vm")
        out[name] = value
    return out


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


@dataclass(frozen=True)
class Binding:
    """`assign:` row. kind is model (a backend:model route glob) or agent (an agent type glob)."""

    kind: str
    pattern: str
    sandbox: str
    lock: bool = False

    def matches(self, route: str, agent_type: str) -> bool:
        subject = route if self.kind == "model" else agent_type
        return bool(subject) and fnmatch.fnmatchcase(
            subject.lower(), self.pattern.lower()
        )


def parse_bindings(raw: object) -> tuple[list[Binding], list[str]]:
    rows = raw if isinstance(raw, list) else []
    bindings: list[Binding] = []
    errors: list[str] = []
    for index, row in enumerate(rows, 1):
        if not isinstance(row, dict):
            errors.append(f"assign #{index}: must be a mapping")
            continue
        kinds = [kind for kind in ("model", "agent") if kind in row]
        unknown = sorted(set(row) - {"model", "agent", "sandbox", "lock"})
        target = canonical_name(row.get("sandbox"))
        if len(kinds) != 1 or unknown or not target:
            errors.append(
                f"assign #{index}: needs exactly one of model/agent, a sandbox, optional lock"
            )
            continue
        pattern = str(row[kinds[0]] or "").strip()
        if not pattern:
            errors.append(f"assign #{index}: empty {kinds[0]} pattern")
            continue
        bindings.append(
            Binding(kinds[0], pattern, target, bool(row.get("lock", False)))
        )
    return bindings, errors


@dataclass(frozen=True)
class Resolution:
    profile: SandboxProfile | None
    source: (
        str  # locked binding | session | binding | default, maybe "raised to parent"
    )
    error: str = ""
    locked_by: Binding | None = None


def resolve(
    *,
    default: str,
    raw_profiles: object,
    bindings: list[Binding],
    override: str | None,
    route: str,
    agent_type: str = "",
    floor: SandboxProfile | None = None,
) -> Resolution:
    """Which profile applies: locked binding, session override, first binding, default."""
    profiles, errors = parse_profiles(raw_profiles)
    matching = [binding for binding in bindings if binding.matches(route, agent_type)]
    locked = next((binding for binding in matching if binding.lock), None)
    if locked is not None:
        name, source = (
            locked.sandbox,
            f"binding {locked.kind}={locked.pattern} (locked)",
        )
    elif override:
        name, source = canonical_name(override), "session"
    elif matching:
        name, source = (
            matching[0].sandbox,
            f"binding {matching[0].kind}={matching[0].pattern}",
        )
    else:
        name, source = canonical_name(default) or "full", "default"
    profile = profiles.get(name)
    if profile is None:
        reason = (
            errors.get(name)
            or f"unknown sandbox profile {name!r} (known: {', '.join(sorted(profiles))})"
        )
        return Resolution(
            None, source, f"error: sandbox unavailable ({reason})", locked
        )
    if floor is not None and profile.rank < floor.rank:
        profile, source = floor, f"{source}, raised to parent {floor.name}"
    return Resolution(profile, source, "", locked)
