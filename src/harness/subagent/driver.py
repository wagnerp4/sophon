from __future__ import annotations

import copy
import dataclasses

from harness.gate import Harness
from harness.subagent.filter import filter_child_tools
from harness.subagent.seed import completed_turn_seed
from harness.subagent.types import DELEGATION_SCOPE, SubagentResult, SubagentRun, SubagentStartRequest


def clone_child_session(
    parent_state: object,
    *,
    depth: int,
    seed: list[dict[str, object]],
    agent_type: str,
) -> object:
    child = copy.copy(parent_state)
    child.messages = [dict(item) for item in seed]
    child.delegation_depth = int(depth)
    child.quiet = True
    child.subagent_agent_type = str(agent_type or "general")
    child.last_permission = ""
    child.shell_session = None
    child.last_subagent_run = None
    parent_harness = getattr(parent_state, "harness", None)
    if isinstance(parent_harness, Harness):
        child.harness = Harness(
            project_root=parent_harness.project_root,
            # Every field, so a policy that failed closed (problem) stays closed in the child.
            policy=dataclasses.replace(
                parent_harness.policy,
                allow=list(parent_harness.policy.allow),
                ask=list(parent_harness.policy.ask),
                deny=list(parent_harness.policy.deny),
            ),
            mode_override=parent_harness.mode_override,
            # A child resolves its own agent binding, but never below the profile its parent runs in.
            sandbox_override=parent_harness.sandbox_override,
            sandbox_floor=_floor(parent_harness),
            session_allow=list(parent_harness.session_allow),
            session_bindings=list(parent_harness.session_bindings),
            # The PreToolUse gate: a delegated call must pass the same hooks as the parent's.
            hooks=parent_harness.hooks,
            trusted=parent_harness.trusted,
            install_root=parent_harness.install_root,
            install_policy=parent_harness.install_policy,
        )
    return child


def _floor(parent: Harness) -> object:
    """The parent's profile, or its error: a parent without a valid profile gets a child without one."""
    resolution = parent.resolve_sandbox()
    return resolution.profile if resolution.profile is not None else (resolution.error or "parent profile unresolved")


def map_stop_reason(raw: str) -> str:
    token = str(raw or "stop").strip().lower()
    if token in ("completed", "stop", "end_turn"):
        return "completed"
    if token in ("aborted", "cancelled", "canceled"):
        return "aborted"
    if token in ("max-tokens", "max_tokens", "length"):
        return "max-tokens"
    if token in ("refusal", "content_filter"):
        return "refusal"
    if token in ("error",):
        return "error"
    return "completed"


def run_in_process(
    parent_state: object,
    request: SubagentStartRequest,
    provider: str,
    child_depth: int,
    *,
    complete_turn=None,
    session_tools=None,
    execute_tool=None,
) -> SubagentRun:
    import uuid

    from cli.advisor_call import subagent_advisor
    from cli.agent_runtime import inject_system_extra, run_tool_loop
    from cli.chat_events import subagent_span

    if session_tools is None or execute_tool is None:
        from cli.chat import _execute_one_tool, _session_tool_bundle

        if session_tools is None:
            session_tools = _session_tool_bundle
        if execute_tool is None:
            execute_tool = _execute_one_tool

    run_id = uuid.uuid4().hex[:12]
    if provider == "fork":
        seed = completed_turn_seed(list(getattr(parent_state, "messages", None) or []))
    else:
        seed = []
    with subagent_span(
        parent_state,
        run_id=run_id,
        provider=provider,
        depth=child_depth,
        agent_type=request.agent_type,
        label=request.description,
        prompt=request.prompt,
        seed_len=len(seed),
    ) as span:
        child = clone_child_session(
            parent_state,
            depth=child_depth,
            seed=seed,
            agent_type=request.agent_type,
        )
        if span.events is not None:
            # The child logs into its own span subtree, not the parent's turn.
            child.events = span.events
        # The parent's advisor route, with the parent's budget: a child cannot advise past the parent's caps.
        advisor = subagent_advisor(parent_state, child)
        tools, extra = session_tools(child)
        tools = filter_child_tools(list(tools or []), request.agent_type)
        call_messages = [dict(m) for m in list(getattr(child, "messages", None) or [])]
        call_messages.append({"role": "user", "content": request.prompt})
        extras = [DELEGATION_SCOPE]
        # sophon-004: the parent's repo rules go first, so the child follows the same AGENTS.md.
        parent_rules = getattr(getattr(parent_state, "last_rules", None), "text", "")
        if getattr(parent_state, "rules_enabled", False) and parent_rules:
            extras.insert(0, parent_rules)
        if extra:
            extras.append(extra)
        call_messages = inject_system_extra(call_messages, "\n\n".join(extras))
        try:
            outcome = run_tool_loop(
                child,
                call_messages,
                tools=tools,
                execute_tool=execute_tool,
                complete_turn=complete_turn,
                advisor=advisor,
            )
            text = str(outcome.text or "").strip()
            stop = map_stop_reason(outcome.stop_reason)
            diagnostic = None
        except Exception as exc:
            text = ""
            stop = "error"
            diagnostic = str(exc)
        span.stop_reason = stop
        span.diagnostic = diagnostic
        span.output = text
    run = SubagentRun(
        id=run_id,
        provider=provider,
        depth=child_depth,
        agent_type=request.agent_type,
        label=request.description,
        result=SubagentResult(output=text, stop_reason=stop, diagnostic=diagnostic),
        seed_len=len(seed),
    )
    setattr(parent_state, "last_subagent_run", run)
    return run
