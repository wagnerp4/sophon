from __future__ import annotations

import os
import stat
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import yaml

HARNESS_DIRNAME = ".sophon"
HARNESS_FILE = "harness.yaml"
HARNESS_LOCAL_FILE = "harness.local.yaml"
HOOKS_FILE = "hooks.yaml"  # repo-level hooks (hooks package); trusted roots only
# mcp.yaml starts MCP servers and injected.yaml adds tool names; both are read at start.
MCP_FILE = "mcp.yaml"
INJECTED_FILE = "injected.yaml"
APPROVALS_FILE = "hook-approvals.json"  # which project hooks the human accepted (hooks.approval)
MODES = ("plan", "chat", "agent")
_MAX_POLICY_BYTES = 1 << 20

@dataclass
class Policy:
    workspace: str = "."
    mode: str = "agent"
    sandbox: str = "full"
    allow: list[str] = field(default_factory=list)
    ask: list[str] = field(default_factory=list)
    deny: list[str] = field(default_factory=list)
    sandboxes: dict[str, Any] = field(default_factory=dict)  # raw; parsed by harness.sandbox_profile
    assign: list[Any] = field(default_factory=list)
    tool_sets: Any = field(default_factory=dict)  # raw; parsed by harness.toolset
    # Sandbox settings that could not be read. Any one of them makes the sandbox resolve to an error.
    sandbox_errors: list[str] = field(default_factory=list)
    # Set when a policy file is there but cannot be used. The gate then refuses gated tools.
    problem: str = ""

    def workspace_path(self, project_root: Path) -> Path:
        raw = (self.workspace or ".").strip() or "."
        target = Path(raw).expanduser()
        if not target.is_absolute():
            target = Path(project_root) / target
        try:
            return target.resolve()
        except OSError:
            return target


def default_policy() -> Policy:
    return Policy(
        workspace=".",
        mode="agent",
        allow=[],
        ask=[],
        deny=[],
    )


def harness_dir(project_root: Path) -> Path:
    return Path(project_root) / HARNESS_DIRNAME


def harness_yaml_path(project_root: Path) -> Path:
    return harness_dir(project_root) / HARNESS_FILE


def harness_local_path(project_root: Path) -> Path:
    return harness_dir(project_root) / HARNESS_LOCAL_FILE


def policy_file_paths(project_root: Path) -> tuple[Path, Path]:
    return harness_yaml_path(project_root), harness_local_path(project_root)


def load_policy(project_root: Path) -> Policy:
    merged = default_policy()
    root = Path(project_root)
    for path in policy_file_paths(root):
        try:
            overlay = _read_policy_file(path)
        except PolicyUnusable as exc:
            # Fail closed. Landlock does not cover chmod, so a confined command can make the file
            # unreadable, and the defaults would then lift the sandbox and the deny rules it set.
            return Policy(mode="plan", sandbox="read-only", problem=f"{path.name}: {exc}")
        if overlay is not None:
            merged = merge_policy(merged, overlay, replace_lists=False)
    return merged


def without_grants(policy: Policy) -> Policy:
    """The policy of a repo the human has not trusted: its restrictions stay, its grants go.

    A cloned repo can ship a harness.yaml. Its allow rules and a wider workspace would skip the
    prompts that protect the human from that repo.
    """
    return replace(policy, allow=[], workspace=".")


def held_to(policy: Policy, install: Policy) -> Policy:
    """The policy of an opened repo, held to what the user's own policy in the sophon folder forbids.

    Only restrictions carry over: deny and ask rules, a plan or chat mode, and an unusable file.
    The sandbox is held in the gate, because it depends on the model in use.
    """
    problem = policy.problem or (f"sophon's own {install.problem}" if install.problem else "")
    return replace(
        policy,
        ask=_unique([*install.ask, *policy.ask]),
        deny=_unique([*install.deny, *policy.deny]),
        mode=install.mode if policy.mode == "agent" else policy.mode,
        problem=problem,
    )


def merge_policy(base: Policy, overlay: Policy, *, replace_lists: bool = False) -> Policy:
    if replace_lists:
        allow = list(overlay.allow)
        ask = list(overlay.ask)
        deny = list(overlay.deny)
    else:
        allow = _unique(list(base.allow) + list(overlay.allow))
        ask = _unique(list(base.ask) + list(overlay.ask))
        deny = _unique(list(base.deny) + list(overlay.deny))
    mode = overlay.mode if overlay.mode in MODES else base.mode
    workspace = overlay.workspace if overlay.workspace else base.workspace
    sandbox = overlay.sandbox if overlay.sandbox else base.sandbox
    # Profiles merge by name. Overlay bindings go first, because the first match wins.
    sandboxes = {**base.sandboxes, **overlay.sandboxes}
    assign = list(overlay.assign) + list(base.assign)
    # tool_sets is one mapping: the overlay's replaces the base's, as mode and sandbox do.
    tool_sets = overlay.tool_sets or base.tool_sets
    return Policy(
        workspace=workspace, mode=mode, sandbox=sandbox, allow=allow, ask=ask, deny=deny,
        sandboxes=sandboxes, assign=assign, tool_sets=tool_sets,
        sandbox_errors=[*base.sandbox_errors, *overlay.sandbox_errors],
    )  # fmt: skip


def policy_from_mapping(data: dict[str, Any] | None) -> Policy:
    payload = data if isinstance(data, dict) else {}
    perms = payload.get("permissions")
    if not isinstance(perms, dict):
        perms = {}
    mode = str(payload.get("mode") or "agent").strip().lower()
    if mode not in MODES:
        mode = "agent"
    from harness.sandbox_profile import canonical_name

    # Not normalize_sandbox: that maps unknown names to full, which would turn a profile name into no sandbox.
    sandbox, errors = "", []
    if "sandbox" in payload:
        raw = payload["sandbox"]
        sandbox = canonical_name(raw) if isinstance(raw, str) else ""
        if not sandbox:
            # YAML reads off, no and false as a boolean. Dropping it would leave sandbox full.
            errors.append(f"sandbox: needs a profile name, got {raw!r}")
    sandboxes, assign = payload.get("sandboxes", {}), payload.get("assign", [])
    if not isinstance(sandboxes, dict):
        errors.append(f"sandboxes: must be a mapping of profiles, got {type(sandboxes).__name__}")
        sandboxes = {}
    if not isinstance(assign, list):
        errors.append(f"assign: must be a list of rows, got {type(assign).__name__}")
        assign = []
    workspace = str(payload.get("workspace") or ".").strip() or "."
    return Policy(
        workspace=workspace,
        mode=mode,
        sandbox=sandbox,
        allow=_string_list(perms.get("allow")),
        ask=_string_list(perms.get("ask")),
        deny=_string_list(perms.get("deny")),
        sandboxes=dict(sandboxes),
        assign=list(assign),
        tool_sets=payload.get("tool_sets") or {},
        sandbox_errors=errors,
    )


def policy_to_mapping(policy: Policy) -> dict[str, Any]:
    return {
        "workspace": policy.workspace,
        "mode": policy.mode,
        "sandbox": policy.sandbox,
        "permissions": {
            "allow": list(policy.allow),
            "ask": list(policy.ask),
            "deny": list(policy.deny),
        },
        **({"sandboxes": dict(policy.sandboxes)} if policy.sandboxes else {}),
        **({"assign": list(policy.assign)} if policy.assign else {}),
        **({"tool_sets": policy.tool_sets} if policy.tool_sets else {}),
    }


def append_allow_rules(path: Path, rules: list[str]) -> list[str]:
    added: list[str] = []
    data: dict[str, Any] = {}
    if path.is_file():
        loaded = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        if isinstance(loaded, dict):
            data = loaded
    perms = data.get("permissions")
    if not isinstance(perms, dict):
        perms = {}
        data["permissions"] = perms
    allow = _string_list(perms.get("allow"))
    for rule in rules:
        text = str(rule).strip()
        if not text or text in allow:
            continue
        allow.append(text)
        added.append(text)
    perms["allow"] = allow
    if "workspace" not in data:
        data["workspace"] = "."
    if "mode" not in data:
        data["mode"] = "agent"
    path.parent.mkdir(parents=True, exist_ok=True)
    dumped = yaml.safe_dump(data, sort_keys=False, allow_unicode=True)
    path.write_text(dumped, encoding="utf-8")
    return added


def trusted_rules_path() -> Path:
    """User-level list of repos whose AGENTS.md may be injected (sophon-004); call-time HOME."""
    return Path.home() / ".sophon" / "trusted-rules.txt"


def project_policy_paths(project_root: Path) -> tuple[Path, ...]:
    """Files in the repo's .sophon that the harness reads at start and the model must not write."""
    folder = harness_dir(project_root)
    extra = (folder / HOOKS_FILE, folder / MCP_FILE, folder / INJECTED_FILE)
    return (*policy_file_paths(project_root), *extra)


def user_policy_paths() -> tuple[Path, ...]:
    """User-level files the model must not write: hooks outside any repo, the rules trust list, the
    record of approved project hooks (hooks.approval), and the user's own instructions, which every
    later chat follows. Empty when no home directory can be
    resolved: there is nothing at a home path to protect."""
    try:
        home_sophon = Path.home() / HARNESS_DIRNAME
        return (
            home_sophon / HOOKS_FILE,
            trusted_rules_path(),
            home_sophon / APPROVALS_FILE,
            home_sophon / "instructions.md",
        )
    except RuntimeError:
        return ()


def is_policy_path(path: Path, project_root: Path) -> bool:
    try:
        resolved = path.expanduser().resolve()
    except OSError:
        resolved = path.expanduser()
    protected = []
    # A hook is a command that runs outside the gate: the model must not add one for itself.
    # An MCP server entry starts a process the same way.
    for candidate in (*project_policy_paths(project_root), *user_policy_paths()):
        try:
            protected.append(candidate.resolve())
        except (OSError, RuntimeError):
            protected.append(candidate)  # no resolvable HOME or a link loop: compare as spelled
    return resolved in protected


class _StrictLoader(yaml.SafeLoader):
    """SafeLoader that refuses a key given twice. Last-one-wins would hide which profile is meant."""


def _mapping_without_duplicates(loader: _StrictLoader, node: yaml.MappingNode, deep: bool = False) -> dict:
    seen: list[object] = []
    for key_node, _value in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if key in seen:
            raise yaml.constructor.ConstructorError(None, None, f"duplicate key {key!r}", key_node.start_mark)
        seen.append(key)
    return loader.construct_mapping(node, deep=deep)


_StrictLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _mapping_without_duplicates)


class PolicyUnusable(ValueError):
    """A policy file exists but cannot be read as a policy."""


def _read_policy_file(path: Path) -> Policy | None:
    loaded = read_policy_mapping(path)
    return None if loaded is None else policy_from_mapping(loaded)


def read_policy_mapping(path: Path) -> dict[str, Any] | None:
    """The mapping in a policy file, None when there is no file. PolicyUnusable for anything else."""
    try:
        # Not os.path.lexists: it says "absent" for any error, and a command that can chmod
        # .sophon to 000 would turn the policy off. Only a missing file counts as absent.
        info = os.lstat(path)
    except FileNotFoundError:
        return None
    except OSError:
        info = None  # the open below reports it
    if info is not None and stat.S_ISLNK(info.st_mode):
        # The target may lie in a folder a confined command can write, which would let it
        # rewrite the policy.
        raise PolicyUnusable("a link; keep policy files as regular files in .sophon")
    try:
        flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
        flags |= getattr(os, "O_NOFOLLOW", 0)
        with os.fdopen(os.open(path, flags), "rb") as handle:
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                raise PolicyUnusable("not a regular file")
            data = handle.read(_MAX_POLICY_BYTES + 1)
        if len(data) > _MAX_POLICY_BYTES:
            raise PolicyUnusable("larger than 1 MiB")
        loaded = yaml.load(data.decode("utf-8"), Loader=_StrictLoader)  # a SafeLoader subclass
    except PolicyUnusable:
        raise
    except OSError as exc:
        raise PolicyUnusable(exc.strerror or type(exc).__name__) from None
    except UnicodeDecodeError:
        raise PolicyUnusable("not UTF-8") from None
    except yaml.constructor.ConstructorError as exc:
        raise PolicyUnusable(f"not valid YAML: {exc.problem}") from None
    except (yaml.YAMLError, RecursionError, ValueError, TypeError, AttributeError):
        # The last three come from tag constructors: !!int abc, !!timestamp x.
        raise PolicyUnusable("not valid YAML") from None
    if loaded is None:
        loaded = {}  # an empty file
    if not isinstance(loaded, dict):
        raise PolicyUnusable("not a mapping")
    return loaded


def _string_list(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for item in value:
        text = str(item).strip()
        if not text or text in seen:
            continue
        seen.add(text)
        out.append(text)
    return out


def _unique(items: list[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for item in items:
        text = str(item).strip()
        if not text or text in seen:
            continue
        seen.add(text)
        out.append(text)
    return out
