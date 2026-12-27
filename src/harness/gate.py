from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from harness.approval import (
    DECISION_DENY,
    DECISION_ONCE,
    DECISION_PERSIST,
    AuthResult,
    PermissionRequest,
    path_in_workspace,
)
from harness.match import (
    allow_command,
    any_command_match,
    persist_plan,
    rule_matches,
    split_compound,
)
from harness.policy import (
    Policy,
    append_allow_rules,
    harness_dir,
    harness_local_path,
    held_to,
    is_policy_path,
    load_policy,
    policy_file_paths,
    without_grants,
)
from harness.risk import assess_risk
from harness.sandbox_profile import VM_ACTING_TOOLS, VM_TOOL_NAMES
from harness.toolset import (
    PROFILE,
    ToolSetChoice,
    ToolSetConfig,
    choose_toolset,
    parse_toolset_config,
    select_tools,
)

GATED_TOOLS = (
    frozenset(
        {
            "shell_exec",
            "editor_propose_edit",
            "memory_propose",
            "subagent",
            "subagent_fork",
            "github_create",
            "write_file",
        }
    )
    | VM_ACTING_TOOLS
)
# vm_type takes at most TYPE_PROMPT_LIMIT characters (integrations/shell/vm.py), so its whole text,
# escaped, fits: nothing typed into the VM is left out of the prompt.
_SUMMARY_LIMIT = 2400
# What the prompt says a vm tool will do. Each one asks unless an allow rule covers it.
_VM_REASONS = {
    "vm_restore": "rolls the VM back to the checkpoint: everything done in it since is lost",
    "vm_screenshot": "the screenshot goes to the model",
}
PLAN_LIKE_MODES = frozenset({"plan", "chat"})
# TODO: net allow-list is separate from the filesystem sandbox.

_CIRCUIT_PATTERNS = (
    re.compile(r"\brm\b[^;&\n]*-[a-zA-Z]*r[a-zA-Z]*f[a-zA-Z]*\s+[/~](?:\s|$)", re.IGNORECASE),
    re.compile(r"\brm\b[^;&\n]*-[a-zA-Z]*f[a-zA-Z]*r[a-zA-Z]*\s+[/~](?:\s|$)", re.IGNORECASE),
    re.compile(r"\brm\s+-[a-zA-Z]*rf[a-zA-Z]*\s+/(?:\s|$)", re.IGNORECASE),
    re.compile(r"\bformat-volume\b", re.IGNORECASE),
    re.compile(r"\bclear-disk\b", re.IGNORECASE),
    re.compile(r"\b(stop-computer|restart-computer)\b", re.IGNORECASE),
    re.compile(r"(?:^|\s)shutdown(?:\s|$)", re.IGNORECASE),
    re.compile(
        r"remove-item\b[^;&\n]*-recurse[^;&\n]*(?:\s|^)(?:[a-z]:\\|/|~|\$home)(?:\s|$)",
        re.IGNORECASE,
    ),
)


AskFn = Callable[[PermissionRequest], str]


@dataclass
class Harness:
    project_root: Path
    policy: Policy
    mode_override: str | None = None
    sandbox_override: str | None = None
    shell_override: str | None = None  # from /sandbox enter NAME: undone by leave, never persisted
    session_allow: list[str] = field(default_factory=list)
    # Set by ensure_harness on every use, so a /model or /backend switch re-resolves the profile.
    route: str = ""
    agent_type: str = ""
    sandbox_floor: object | None = None  # parent's profile for a subagent child
    session_bindings: list = field(default_factory=list)
    # hooks.engine.HookEngine, or None. Duck-typed: the gate asks only pre_tool_use().
    hooks: object | None = None
    # False for an opened repo the human has not trusted: its policy may restrict, never grant.
    trusted: bool = True
    # sophon's own folder and its policy, when project_root is another repo: the user's restrictions
    # there hold in every repo they open.
    install_root: Path | None = None
    install_policy: Policy | None = None

    @property
    def mode(self) -> str:
        if self.mode_override in ("plan", "chat", "agent"):
            return self.mode_override
        return self.policy.mode if self.policy.mode in ("plan", "chat", "agent") else "agent"

    def resolve_sandbox(self):
        from harness.sandbox_profile import Resolution

        try:
            return self._resolve_sandbox()
        except Exception as exc:  # noqa: BLE001 - whatever the policy holds, the answer is a refusal
            return Resolution(None, "error", f"error: sandbox unavailable (policy: {type(exc).__name__}: {exc})")

    def _resolve_sandbox(self):
        from harness.sandbox_profile import Resolution, parse_bindings, resolve

        bindings, errors = parse_bindings(self.policy.assign)
        problems = [*self.policy.sandbox_errors, *errors]
        if problems:
            # A row with a typo may be the locked binding meant for this model: resolve nothing.
            more = f" (+{len(problems) - 1} more, /sandbox list)" if len(problems) > 1 else ""
            return Resolution(None, "policy", f"error: sandbox unavailable ({problems[0]}{more})")
        return resolve(
            default=self.policy.sandbox or "full",
            raw_profiles=self.policy.sandboxes,
            bindings=[*self.session_bindings, *bindings],
            override=self.sandbox_override,
            route=self.route,
            agent_type=self.agent_type,
            floor=self._floor(),
        )

    def _floor(self) -> object | None:
        """What the parent of a subagent and the user's own policy hold this session to."""
        from harness.sandbox_profile import combine

        floors = [floor for floor in (self.sandbox_floor, self._install_floor()) if floor is not None]
        error = next((floor for floor in floors if isinstance(floor, str)), None)
        if error is not None or not floors:
            return error
        return floors[0] if len(floors) == 1 else combine(floors[1], floors[0])

    def _install_floor(self) -> object | None:
        """The profile the user's own policy gives this model, or its error; None when it sets none."""
        from harness.sandbox_profile import parse_bindings, resolve

        own = self.install_policy
        if own is None:
            return None
        bindings, errors = parse_bindings(own.assign)
        problems = [*own.sandbox_errors, *errors]
        if problems:
            return problems[0]
        if not bindings and own.sandbox in ("", "full"):
            return None
        resolution = resolve(
            default=own.sandbox or "full",
            raw_profiles=own.sandboxes,
            bindings=bindings,
            override=None,
            route=self.route,
            agent_type=self.agent_type,
        )
        return resolution.profile if resolution.profile is not None else resolution.error

    @property
    def sandbox(self) -> str:
        """Runner mode of the active profile. "invalid" when it does not resolve; the runner refuses that."""
        resolution = self.resolve_sandbox()
        return resolution.profile.mode if resolution.profile is not None else "invalid"

    @property
    def sandbox_profile(self):
        return self.resolve_sandbox().profile

    def toolset_config(self) -> ToolSetConfig:
        return parse_toolset_config(self.policy.tool_sets)

    def toolset_choice(self, context_window: int | None) -> ToolSetChoice | None:
        """The tool set this route is offered. A profile with a tools: list replaces the default."""
        profile = self.sandbox_profile
        if profile is not None and profile.tools:
            return ToolSetChoice(PROFILE, f"profile {profile.name} sets tools:")
        if context_window is None:
            return None
        return choose_toolset(self.toolset_config(), route=self.route, context_window=context_window)

    def filter_schema(self, rows: list, *, context_window: int | None = None) -> list:
        """Inventory rows the model is offered. Injected tools go under net: none.

        context_window (tokens) picks the route's tool set (harness.toolset) before the profile's
        allow-list applies. Without it, every row is kept, as before.
        """
        profile = self.sandbox_profile
        choice = self.toolset_choice(context_window)
        offered = rows
        if choice is not None and choice.name != PROFILE:
            offered = select_tools(rows, choice, self.toolset_config(), route=self.route)
        if profile is None:
            return offered
        return [
            row
            for row in offered
            if profile.allows_tool(row.name) and not (profile.net == "none" and row.origin == "injected")
        ]

    def set_sandbox(self, sandbox: str) -> str:
        from harness.sandbox_profile import canonical_name, parse_profiles

        name = canonical_name(sandbox)
        profiles, errors = parse_profiles(self.policy.sandboxes)
        if name in errors:
            raise ValueError(errors[name])
        if name not in profiles:
            raise ValueError(f"sandbox must be one of: {', '.join(sorted(profiles))}")
        locked = self.resolve_sandbox().locked_by
        if locked is not None:
            raise ValueError(f"locked by binding {locked.kind}={locked.pattern} -> {locked.sandbox}")
        self.sandbox_override = name
        return name

    def set_mode(self, mode: str) -> str:
        token = str(mode or "").strip().lower()
        if token not in ("plan", "chat", "agent"):
            raise ValueError("mode must be plan, chat, or agent")
        self.mode_override = token
        return token

    def workspace_path(self) -> Path:
        return self.policy.workspace_path(self.project_root)

    def reload(self) -> None:
        current_mode = self.mode_override
        self.policy, self.install_policy = _project_policy(
            self.project_root, self.trusted, self.install_root
        )
        self.mode_override = current_mode

    def persist_rules(self, rules: list[str]) -> list[str]:
        local = harness_local_path(self.project_root)
        if harness_dir(self.project_root).is_symlink() or local.is_symlink():
            # The link may lead to another repo's policy, which would then grant there too.
            added = [rule for rule in rules if rule not in self.session_allow]
        else:
            added = append_allow_rules(local, rules)
        for rule in added:
            if rule not in self.policy.allow:
                self.policy.allow.append(rule)
            if rule not in self.session_allow:
                self.session_allow.append(rule)
        return added

    def describe(self) -> str:
        workspace = self.workspace_path()
        shared, local = policy_file_paths(self.project_root)
        lines = [f"policy problem: {self.policy.problem}"] if self.policy.problem else []
        lines += [
            f"mode: {self.mode}",
            f"sandbox: {_describe_sandbox(self)}",
            f"workspace: {workspace}",
            f"policy: {shared} ({_file_state(shared)})",
            f"local: {local} ({_file_state(local)})",
            f"allow: {_format_rules(self.policy.allow)}",
            f"ask: {_format_rules(self.policy.ask)}",
            f"deny: {_format_rules(self.policy.deny)}",
        ]
        if self.session_allow:
            lines.append(f"session allow: {_format_rules(self.session_allow)}")
        return "\n".join(lines)

    def authorize(
        self,
        tool: str,
        arguments: dict[str, Any] | None = None,
        *,
        cwd: Path | None = None,
        target: Path | None = None,
        ask: AskFn | None = None,
        human: bool = False,
    ) -> AuthResult:
        args = arguments if isinstance(arguments, dict) else {}
        command = str(args.get("command") or "").strip()
        cwd_path = Path(cwd) if cwd is not None else Path.cwd()
        workspace = self.workspace_path()
        if human and tool == "shell_exec":
            # Typed by the human in shell mode. Inside a confined profile the sandbox is the guard,
            # so no 1/2/3 prompt. Deny rules still hold, and in full mode the prompt stays.
            resolution = self.resolve_sandbox()
            confined = resolution.profile is not None and resolution.profile.mode != "full"
            if confined and not _matches_deny(self.policy.deny, tool, command=command, target=target):
                return AuthResult.allow("human in sandbox")
        resolution = self.resolve_sandbox()
        if resolution.error:
            # Without a valid profile nothing says what the model may touch, so no tool runs.
            return AuthResult.deny(resolution.error.removeprefix("error: "))
        if not resolution.profile.allows_tool(tool):
            return AuthResult.deny(f"sandbox profile {resolution.profile.name} does not allow {tool}")
        # PreToolUse runs after the sandbox check and before the rules (docs/direction/hooks.md).
        hook = self.hooks.pre_tool_use(tool, args) if self.hooks is not None else None
        if hook is not None and hook.decision == "deny":
            return AuthResult.deny(f"blocked by hook: {hook.reason}")
        result = self._evaluate(
            tool,
            command=command,
            cwd=cwd_path,
            target=target,
            workspace=workspace,
            arguments=args,
        )
        if result.verdict != "ask" or result.request is None:
            return result
        # A hook's allow only skips the prompt. Deny rules, plan mode and the circuit breaker still stand.
        if hook is not None and hook.decision == "allow" and result.request.reason != "circuit breaker":
            return AuthResult.allow("allow by hook")
        _describe_risk(result.request, tool, target=target, workspace=workspace, profile=resolution.profile)
        decision = ask(result.request) if ask is not None else DECISION_DENY
        if decision == DECISION_PERSIST:
            self.persist_rules(result.persist_rules)
            result.allowed = True
            result.permission = "ask:persist"
            result.message = ""
            return result
        if decision == DECISION_ONCE:
            result.allowed = True
            result.permission = "ask:once"
            result.message = ""
            return result
        result.allowed = False
        result.permission = "ask:deny"
        result.message = "error: permission denied (declined)"
        return result

    def _evaluate(
        self,
        tool: str,
        *,
        command: str,
        cwd: Path,
        target: Path | None,
        workspace: Path,
        arguments: dict[str, Any] | None = None,
    ) -> AuthResult:
        plan = persist_plan(tool, command=command, target=target)
        request = PermissionRequest(
            tool=tool,
            summary=_summary(tool, command=command, target=target, arguments=arguments),
            persist_rules=list(plan.rules),
            cwd=str(cwd),
            workspace=str(workspace),
            reason="",
            persist_note=" ".join(plan.notes),
        )
        if tool in ("editor_propose_edit", "memory_propose") and target is not None:
            roots = (self.project_root, self.install_root)
            if any(is_policy_path(target, root) for root in roots if root is not None):
                return AuthResult.deny("harness policy files cannot be edited by the model")
        if self.policy.problem and _is_gated(tool, target, workspace):
            return AuthResult.deny(
                f"policy file unusable ({self.policy.problem}); fix it, then /permissions reload"
            )
        if self.mode in PLAN_LIKE_MODES and _is_gated(tool, target, workspace):
            return AuthResult.deny(f"{self.mode} mode")
        if tool == "shell_exec" and _circuit_breaker(command):
            request.reason = "circuit breaker"
            return AuthResult.ask(request, reason="circuit breaker")
        if _matches_deny(self.policy.deny, tool, command=command, target=target):
            return AuthResult.deny("deny rule")
        if _matches_ask(self.policy.ask, tool, command=command, target=target):
            request.reason = "ask rule"
            return AuthResult.ask(request, reason="ask rule")
        if _matches_allow(self.policy.allow + self.session_allow, tool, command=command, target=target):
            return AuthResult.allow("allow rule")
        if tool == "shell_exec" and self.sandbox == "vm" and self.trusted:
            return AuthResult.allow("vm sandbox")
        if tool == "shell_exec":
            request.reason = "shell_exec"
            return AuthResult.ask(request, reason="shell_exec")
        if tool == "github_create":
            request.reason = "github_create"
            return AuthResult.ask(request, reason="github_create")
        if tool == "write_file":
            # A task-mode file write: asks unless an allow rule covers it. Headless runs have no one
            # to ask, so the suite allows it only when its write-tool switch is on.
            request.reason = "write_file"
            return AuthResult.ask(request, reason="write_file")
        if tool in VM_TOOL_NAMES:
            request.reason = _VM_REASONS.get(tool, "acts on the VM")
            return AuthResult.ask(request, reason=tool)
        if tool in ("editor_propose_edit", "memory_propose", "shell_cd"):
            if not path_in_workspace(target, workspace):
                request.reason = "outside workspace"
                return AuthResult.ask(request, reason="outside workspace")
        return AuthResult.allow("default")


def _describe_risk(
    request: PermissionRequest, tool: str, *, target: Path | None, workspace: Path, profile: object
) -> None:
    """Fill the request's risk fields from the call, its target and the sandbox profile."""
    assessed = assess_risk(tool, target=target, workspace=workspace)
    request.risk = assessed.risk
    request.in_project = assessed.in_project
    request.undo = assessed.undo
    request.network = assessed.network
    request.sandbox_profile = str(getattr(profile, "name", "") or "")
    request.sandbox_mode = str(getattr(profile, "mode", "") or "")


def _project_policy(
    root: Path, trusted: bool, install_root: Path | None
) -> tuple[Policy, Policy | None]:
    """The repo's policy, held to the user's own one when that is another folder's; and that one."""
    policy = load_policy(root)
    if not trusted:
        policy = without_grants(policy)
    if install_root is None:
        return policy, None
    install = load_policy(install_root)
    return held_to(policy, install), install


def load_harness(
    project_root: Path, *, trusted: bool = True, install_root: Path | None = None
) -> Harness:
    root = Path(project_root).resolve()
    own = Path(install_root).resolve() if install_root is not None else None
    if own == root:
        own = None
    policy, install = _project_policy(root, trusted, own)
    return Harness(
        project_root=root,
        policy=policy,
        trusted=trusted,
        install_root=own,
        install_policy=install,
    )


def ensure_harness(state: object) -> Harness:
    current = getattr(state, "harness", None)
    if not isinstance(current, Harness):
        root = getattr(state, "project_root", None)
        current = load_harness(Path(root) if root is not None else Path.cwd())
        setattr(state, "harness", current)
    current.route = route_of(state)
    # agent: rows name subagent types; the top-level chat is no subagent, whatever the field says.
    child = int(getattr(state, "delegation_depth", 0) or 0) > 0
    current.agent_type = str(getattr(state, "subagent_agent_type", "") or "") if child else ""
    return current


def route_of(state: object) -> str:
    """backend:model, the key `assign: - model:` globs match. hf uses the preset or the folder name."""
    backend = str(getattr(state, "backend_id", "") or "")
    if not backend:
        return ""
    if backend == "hf":
        model = getattr(state, "preset_key", None) or Path(str(getattr(state, "model_path", "") or "")).name
    else:
        model = getattr(state, "server_model", None) or ""
    return f"{backend}:{model}"


def _describe_sandbox(harness: Harness) -> str:
    resolution = harness.resolve_sandbox()
    if resolution.profile is None:
        return f"{resolution.error} [{resolution.source}]"
    profile = resolution.profile
    return f"{profile.name} (mode {profile.mode}, backend {profile.shell_backend}) [{resolution.source}]"


def _is_gated(tool: str, target: Path | None, workspace: Path) -> bool:
    if tool in GATED_TOOLS:
        return True
    if tool == "shell_cd" and not path_in_workspace(target, workspace):
        return True
    return False


def _matches_deny(rules: list[str], tool: str, *, command: str, target: Path | None) -> bool:
    if command:
        return any_command_match(rules, tool, command)
    return any(rule_matches(rule, tool, command=command, target=target) for rule in rules)


def _matches_ask(rules: list[str], tool: str, *, command: str, target: Path | None) -> bool:
    if command:
        return any_command_match(rules, tool, command)
    return any(rule_matches(rule, tool, command=command, target=target) for rule in rules)


def _matches_allow(rules: list[str], tool: str, *, command: str, target: Path | None) -> bool:
    if command:
        return allow_command(rules, tool, command)
    return any(rule_matches(rule, tool, command=command, target=target) for rule in rules)


def _circuit_breaker(command: str) -> bool:
    parts = split_compound(command) or ([command] if command else [])
    for part in parts:
        for pattern in _CIRCUIT_PATTERNS:
            if pattern.search(part):
                return True
    return False


def _summary(tool: str, *, command: str, target: Path | None, arguments: dict[str, Any] | None = None) -> str:
    if command:
        return command
    if target is not None:
        return str(target)
    if arguments:
        # What the call asks for, e.g. the text vm_type would type. repr escapes control characters in
        # keys and values alike: the model chooses both. A long summary says how much it leaves out.
        shown = ", ".join(
            f"{str(key)!r}={value!r}" for key, value in sorted(arguments.items(), key=lambda item: str(item[0]))
        )
        if len(shown) > _SUMMARY_LIMIT:
            shown = f"{shown[:_SUMMARY_LIMIT]}... ({len(shown) - _SUMMARY_LIMIT} more characters not shown)"
        return f"{tool} {shown}"
    return tool


def _file_state(path: Path) -> str:
    try:
        return "yes" if path.is_file() else "missing"
    except OSError as exc:  # a mode-000 .sophon: newer Pythons raise instead of saying False
        return exc.strerror or type(exc).__name__


def _format_rules(rules: list[str]) -> str:
    if not rules:
        return "(none)"
    return ", ".join(rules)
