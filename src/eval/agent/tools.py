"""The eval's fixed tool set, its harness policy, and the executor that runs each tool call.

Calls run through the same harness gate as the chat, with no one to ask: a call that would need
approval is denied and the denial is counted. Editor writes are not offered, because they need a
human to accept a changeset; a headless run writes files through shell_exec, or through write_file
when the suite's write-tool switch is on (integrations.shell.write_file).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from cli.chat_events import file_write_event
from cli.turn_events import mark_refused
from harness.gate import Harness
from harness.policy import Policy
from harness.sandbox_profile import root_create_request
from integrations.shell.runner import ShellSession
from integrations.shell.tools import (
    SHELL_CD_TOOL,
    SHELL_EXEC_TOOL,
    SHELL_LS_TOOL,
    SHELL_PWD_TOOL,
    SHELL_READ_TOOL,
    execute_shell_tool,
)
from integrations.shell.write_file import (
    WRITE_FILE,
    WRITE_FILE_TOOL,
    execute_write_file,
    write_max_bytes,
)

EVAL_TOOLS: tuple[dict[str, Any], ...] = (
    SHELL_PWD_TOOL,
    SHELL_CD_TOOL,
    SHELL_LS_TOOL,
    SHELL_READ_TOOL,
    SHELL_EXEC_TOOL,
)
# Calls allowed without a prompt. Each shell_exec still passes the circuit breaker and the sandbox.
EVAL_ALLOW_RULES = ("shell_exec", "shell_pwd", "shell_cd", "shell_ls", "shell_read")


def task_tools(write_tool: bool) -> tuple[dict[str, Any], ...]:
    """The tools a task-mode run is offered: the shell set, plus write_file when its switch is on."""
    return (*EVAL_TOOLS, WRITE_FILE_TOOL) if write_tool else EVAL_TOOLS


def task_allow_rules(write_tool: bool) -> tuple[str, ...]:
    """The allow rules of a task-mode run. write_file is allowed only when its switch is on: a headless run cannot ask."""
    return (*EVAL_ALLOW_RULES, WRITE_FILE) if write_tool else EVAL_ALLOW_RULES


@dataclass
class SamplingParams:
    max_new_tokens: int
    temperature: float
    top_p: float


@dataclass
class AttemptState:
    """The fields of a chat session that the tool loop and the shell tools read."""

    backend_id: str
    server_model: str
    params: SamplingParams
    project_root: Path
    tool_max_rounds: int
    harness: Harness | None = None
    shell_session: ShellSession | None = None
    # The session event log, when the caller opened one (cli.chat_events); None otherwise.
    events: object | None = None
    quiet: bool = True
    tool_images: list[str] = field(default_factory=list)
    last_permission: str = ""
    delegation_depth: int = 0
    subagent_agent_type: str = ""
    memory_session: str = ""


def build_harness(workdir: Path, sandbox: str, *, write_tool: bool = False) -> Harness:
    """A harness rooted in the workdir, with a fixed policy and no policy file read from disk."""
    policy = Policy(
        workspace=".", mode="agent", sandbox=sandbox, allow=list(task_allow_rules(write_tool))
    )
    return Harness(project_root=workdir, policy=policy)


def build_session(
    harness: Harness,
    workdir: Path,
    command_timeout_s: float,
    *,
    root_create: bool | None = None,
    root_create_explicit: bool = False,
) -> ShellSession:
    """A shell session set up the way the chat sets it for a profile, rooted in the workdir.

    root_create: the suite's choice to let commands create plain entries at the root, or None to
    take the profile's. An explicit choice, from the user, wins over a profile that is not explicit;
    a profile that names the setting itself wins over a default choice of the suite.
    """
    profile = harness.sandbox_profile
    session = ShellSession(cwd=workdir)
    session.sandbox_mode = harness.sandbox
    session.sandbox_backend = profile.shell_backend if profile is not None else "auto"
    on, explicit = root_create_request(profile)
    # The suite's choice wins unless the profile names the setting itself. An explicit choice from
    # the user wins over anything the profile says.
    profile_explicit = profile is not None and profile.root_create_explicit
    if root_create is not None and (root_create_explicit or not profile_explicit):
        on, explicit = root_create, root_create_explicit
    session.sandbox_root_create = on
    session.sandbox_root_create_explicit = explicit
    session.sandbox_net = ""
    session.sandbox_vm = ""
    session.sandbox_workspace = workdir
    session.policy_root = harness.project_root
    session.sandbox_timeout_s = command_timeout_s
    return session


def argument_problem(schema: dict[str, Any] | None, args: object) -> str | None:
    """Why a call's arguments do not fit the tool's schema, or None. An unknown tool has no schema."""
    if schema is None:
        return "no such tool"
    if not isinstance(args, dict):
        return "arguments are not a JSON object"
    parameters = schema.get("parameters", {})
    props = parameters.get("properties", {})
    for key in parameters.get("required", []):
        if key not in args:
            return f"missing required argument {key!r}"
    for key, value in args.items():
        if key not in props:
            return f"unexpected argument {key!r}"
        if props[key].get("type") == "string" and not isinstance(value, str):
            return f"argument {key!r} must be a string"
    return None


class ToolExecutor:
    """Runs one tool call under the harness. Counts invalid calls and denied calls."""

    def __init__(self, harness: Harness, session: ShellSession, *, write_tool: bool = False) -> None:
        self._harness = harness
        self._session = session
        self._max_bytes = write_max_bytes() if write_tool else 0
        self._schemas = {
            str(tool["function"]["name"]): tool["function"] for tool in task_tools(write_tool)
        }
        self.invalid_calls = 0
        self.denials = 0
        # Every call dispatched, so a run that ends in an error still reports the calls it made.
        self.calls = 0

    def __call__(self, state: AttemptState, call: object) -> str:
        self.calls += 1
        name = str(getattr(call, "name", "") or "")
        args = getattr(call, "arguments", None)
        problem = argument_problem(self._schemas.get(name), args)
        if problem is not None:
            self.invalid_calls += 1
            return f"error: invalid tool call {name or '(no name)'}: {problem}"
        if not isinstance(
            args, dict
        ):  # argument_problem has already rejected anything else
            raise TypeError("validated arguments must be a mapping")
        result = self._harness.authorize(name, args, cwd=self._session.cwd, ask=None)
        state.last_permission = result.permission
        if not result.allowed:
            self.denials += 1
            mark_refused(state)
            return result.message or "error: permission denied"
        if name == WRITE_FILE:
            outcome = execute_write_file(self._session, args, max_bytes=self._max_bytes)
            file_write_event(state, **outcome.event_fields())
            return outcome.text
        try:
            return execute_shell_tool(self._session, name, args)
        except (OSError, ValueError, RuntimeError) as exc:
            return f"error: {exc}"
