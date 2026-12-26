"""Named sandbox profiles. Pure functions, no I/O.

A profile is a named world for tool calls. The four old mode names stay valid as built-ins.
User profiles come from `sandboxes:` in harness.yaml and may not reuse a built-in name.
"""

from __future__ import annotations

import fnmatch
import re
from dataclasses import dataclass, replace

BACKENDS = ("auto", "bwrap", "landlock", "seatbelt", "vm", "full")
_KEYS = frozenset(
    {
        "backend",
        "workspace",
        "description",
        "tools",
        "net",
        "limits",
        "vm",
        "image",
        "display",
        "root_create",
    }
)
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
# The model's handle on a VM from outside the guest (integrations/shell/vm_tools.py): only a vm
# profile has them. The acting ones change the VM: plan and chat mode and research children lose them.
VM_LOOKING_TOOLS = frozenset({"vm_screenshot", "vm_snapshots"})
VM_ACTING_TOOLS = frozenset({"vm_type", "vm_key", "vm_click", "vm_reboot", "vm_snapshot", "vm_restore"})
VM_TOOL_NAMES = VM_LOOKING_TOOLS | VM_ACTING_TOOLS
# How far a profile keeps the host out of reach. A child never runs below its parent.
_RANK = {"full": 0, "workspace-write": 1, "read-only": 2, "vm": 3}
# Host shell backends by the layers they stack: Landlock alone < auto (bubblewrap with Landlock
# inside where both exist) < bubblewrap required < Seatbelt, the macOS one, required. On macOS
# every host shell backend runs on Seatbelt, which has all the Linux layers' rules.
_SHELL_LAYERS = {"landlock": 0, "auto": 1, "bwrap": 2, "seatbelt": 3}
ROOT_CREATE_MODES = ("strict", "allow")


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
    timeout_s: int | None = None  # per command, every backend
    mem_mb: int | None = None  # vm only
    cpus: int | None = None  # vm only
    disk_gb: int | None = None  # vm only; grows an existing disk, never shrinks it
    vm: str = ""  # which VM. Empty is the shared default VM, a name gets a machine of its own
    image: str = "ubuntu"  # guest image for a VM that does not exist yet
    display: bool = False  # virtual GPU and pointer, for desktop work and screenshots
    # allow (the default): a workspace-write command may create plain new entries at the root,
    # where the route keeps the protected names out (bubblewrap with Landlock). strict: it may not.
    # root_create_explicit: the profile names the setting. An explicit allow on a route that cannot
    # keep it is an error; the default falls back to strict with a notice (see sandbox.py).
    root_create: str = "allow"
    root_create_explicit: bool = False
    # Further allow-lists that also have to match. A child held to its parent carries the parent's.
    also_tools: tuple[tuple[str, ...], ...] = ()

    @property
    def mode(self) -> str:
        """The shell runner's mode: full, vm, read-only or workspace-write."""
        if self.backend in ("full", "vm"):
            return self.backend
        return "workspace-write" if self.workspace == "rw" else "read-only"

    @property
    def shell_backend(self) -> str:
        """The backend the shell runs on. net: none needs bubblewrap's empty network namespace:
        Landlock alone stops TCP but leaves UDP and local sockets open. Seatbelt has no network."""
        if self.net == "none" and self.backend in ("auto", "landlock"):
            return "bwrap"
        return self.backend

    @property
    def rank(self) -> int:
        return _RANK[self.mode]

    def allows_tool(self, name: str) -> bool:
        if self.net == "none" and is_network_tool(name):
            return False
        if name in VM_TOOL_NAMES and self.mode != "vm":
            return False  # a VM's screen, keyboard and checkpoints exist only in a vm profile
        return all(
            not patterns or any(fnmatch.fnmatchcase(name, p) for p in patterns)
            for patterns in (self.tools, *self.also_tools)
        )


def combine(child: SandboxProfile, parent: SandboxProfile) -> SandboxProfile:
    """The child's profile held to everything its parent's forbids: never looser on any axis.

    The stricter mode wins, on the host backend that stacks more layers: a read-only child on
    Landlock alone under a bubblewrap parent still runs in bubblewrap. Every tool list has to
    match, net none wins, and each limit takes the smaller value. A VM held to a host shell
    profile is offline: that shell had no network, and the guest reaches the host's loopback.
    """
    base, other = (child, parent) if child.rank > parent.rank else (parent, child)
    backend = base.backend
    if backend in _SHELL_LAYERS and other.backend in _SHELL_LAYERS:
        backend = max(backend, other.backend, key=_SHELL_LAYERS.__getitem__)
    offline = "none" in (child.net, parent.net) or (
        backend == "vm" and other.backend in _SHELL_LAYERS
    )
    lists = [
        p
        for p in (child.tools, *child.also_tools, parent.tools, *parent.also_tools)
        if p
    ]
    limits = {
        key: min(
            (v for v in (getattr(child, key), getattr(parent, key)) if v is not None),
            default=None,
        )
        for key in ("timeout_s", *_VM_ONLY_LIMITS)
    }
    if base.backend != "vm":
        limits.update(dict.fromkeys(_VM_ONLY_LIMITS))
    root_create = "allow" if child.root_create == parent.root_create == "allow" else "strict"
    held = replace(
        base,
        backend=backend,
        root_create=root_create,
        root_create_explicit=child.root_create_explicit or parent.root_create_explicit,
        tools=lists[0] if lists else (),
        also_tools=tuple(dict.fromkeys(lists[1:])),
        net="none" if offline else base.net,
        **limits,
    )
    if held == base:
        return base
    return replace(
        held,
        name=f"{child.name}+{parent.name}",
        description=f"{child.name} held to {parent.name}",
    )


def root_create_request(profile: SandboxProfile | None) -> tuple[bool, bool]:
    """(allow, explicit) for a shell session on this profile. No profile: strict, not explicit."""
    if profile is None:
        return False, False
    return profile.root_create == "allow", profile.root_create_explicit


def literal_pattern(text: str) -> str:
    """A glob that matches text and nothing else."""
    return "".join(f"[{c}]" if c in "*?[" else c for c in text)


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
    unknown = sorted(map(str, set(data) - _KEYS))  # keys of any YAML type
    if unknown:
        raise ProfileError(
            f"profile {key!r}: unknown keys {unknown} (allowed: {sorted(_KEYS)})"
        )
    backend = _word(key, data, "backend", "auto")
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
    if "tools" in data and not tools:
        raise ProfileError(
            f"profile {key!r}: tools: [] allows no tool; leave tools out to allow every tool"
        )
    raw_net = data.get("net")
    if isinstance(raw_net, bool):
        # YAML reads no, off and false as False. Each of them means no network.
        data = {**data, "net": "none" if raw_net is False else "full"}
    net = _word(key, data, "net", "full")
    if net == "engine":
        raise ProfileError(
            f"profile {key!r}: net: engine needs the local engine (engine.md step 9); use none or full"
        )
    if net not in ("none", "full"):
        raise ProfileError(f"profile {key!r}: net must be none or full")
    if net == "none" and backend == "landlock":
        raise ProfileError(
            f"profile {key!r}: net: none needs bubblewrap (Landlock alone leaves UDP and local"
            " sockets open); use backend auto or bwrap"
        )
    limits = _parse_limits(key, backend, data.get("limits", {}))
    description = str(data.get("description") or "")
    machine = _parse_machine(key, backend, data)
    explicit = "root_create" in data
    root_create = _word(key, data, "root_create", "allow")
    if root_create not in ROOT_CREATE_MODES:
        raise ProfileError(f"profile {key!r}: root_create must be strict or allow")
    if explicit and root_create == "allow" and (
        workspace != "rw" or backend not in ("auto", "bwrap")
    ):
        raise ProfileError(
            f"profile {key!r}: root_create allow needs workspace rw and backend auto or bwrap"
            " (Landlock alone cannot keep the protected names out of the root)"
        )
    return SandboxProfile(
        key,
        backend,
        workspace,
        description,
        tuple(item.strip() for item in tools),
        net,
        **limits,
        **machine,
        root_create=root_create,
        root_create_explicit=explicit,
    )


def _word(key: str, data: dict, field: str, default: str) -> str:
    """A setting that is a word. Present but empty, null or not text is an error, not the default."""
    if field not in data:
        return default
    value = data[field]
    if not isinstance(value, str) or not value.strip():
        raise ProfileError(f"profile {key!r}: {field} needs a value, got {value!r}")
    return value.strip().lower()


def _parse_machine(key: str, backend: str, data: dict) -> dict[str, object]:
    given = [name for name in ("vm", "image", "display") if name in data]
    if given and backend != "vm":
        raise ProfileError(f"profile {key!r}: {', '.join(given)}: only with backend vm")
    vm = _word(key, data, "vm", "")
    if vm and (not _VM_NAME.match(vm) or vm == "images"):
        # images is where the base images live, next to the VMs' folders.
        raise ProfileError(
            f"profile {key!r}: vm must be lowercase letters, digits and hyphens, and not images"
        )
    image = _word(key, data, "image", "ubuntu")
    if image not in VM_IMAGES:
        raise ProfileError(
            f"profile {key!r}: image must be one of {', '.join(VM_IMAGES)}"
        )
    display = data.get("display", False)
    if not isinstance(display, bool):
        raise ProfileError(f"profile {key!r}: display must be true or false")
    return {"vm": vm, "image": image, "display": display}


def _parse_limits(key: str, backend: str, raw: object) -> dict[str, int]:
    if not isinstance(raw, dict):
        raise ProfileError(f"profile {key!r}: limits must be a mapping")
    unknown = sorted(map(str, set(raw) - set(_LIMIT_KEYS)))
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
    spelled: dict[str, str] = {}
    for name, data in raw.items() if isinstance(raw, dict) else ():
        key = canonical_name(name)
        if key in spelled:
            # p and P, a_b and a-b are one name. Neither wins: the stricter one may be the one meant.
            errors[key] = f"profiles {spelled[key]!r} and {name!r} are the same name"
            if key not in BUILTINS:
                profiles.pop(key, None)
            continue
        spelled[key] = str(name)
        try:
            profile = parse_profile(str(name), data)
        except ProfileError as exc:
            errors[key] = str(exc)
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
        subject = (route if self.kind == "model" else agent_type).lower()
        pattern = self.pattern.lower()
        # A route is also matched as written: lmstudio:Qwen[8B] is a name, not a character class.
        return bool(subject) and (
            subject == pattern or fnmatch.fnmatchcase(subject, pattern)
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
        unknown = sorted(map(str, set(row) - {"model", "agent", "sandbox", "lock"}))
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
        lock = row.get("lock", False)
        if not isinstance(lock, bool):
            errors.append(f"assign #{index}: lock must be true or false, not {lock!r}")
            continue
        bindings.append(Binding(kinds[0], pattern, target, lock))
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
    floor: SandboxProfile | str | None = None,
) -> Resolution:
    """Which profile applies: locked binding, session override, first binding, default.

    floor is the parent's profile for a subagent, or the parent's error: a parent that has no
    valid profile has a child with none either.
    """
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
    if isinstance(floor, str):
        return Resolution(
            None,
            source,
            f"error: sandbox unavailable (parent: {floor.removeprefix('error: ')})",
            locked,
        )
    profile = None if name in errors else profiles.get(name)
    if profile is None:
        reason = (
            errors.get(name)
            or f"unknown sandbox profile {name!r} (known: {', '.join(sorted(profiles))})"
        )
        return Resolution(
            None, source, f"error: sandbox unavailable ({reason})", locked
        )
    if floor is not None:
        held = combine(profile, floor)
        if held != profile:
            profile, source = held, f"{source}, held to parent {floor.name}"
    return Resolution(profile, source, "", locked)
