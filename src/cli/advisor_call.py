"""The advisor's real API call: the energy gate, the event-log span and the spend ledger, with the
budget kept on the chat session. The tool loop itself stays in cli.agent_runtime."""

from __future__ import annotations

import os
from collections.abc import Callable
from types import SimpleNamespace

from backend.energy.gate import guard_completion, record_completion
from backend.energy.regime import ensure_energy, is_api_backend
from backend.providers import provider_api_key
from cli.advisor import (
    ADVICE_MAX_TOKENS,
    ADVISOR_ENV,
    ADVISOR_MODEL_ENV,
    Advisor,
    AdvisorBudget,
    AdvisorConfig,
    AdvisorDeclined,
    parse_advisor_env,
    parse_advisor_model,
)
from cli.chat_events import model_span

ADVISOR_TEMPERATURE = 0.2
PURPOSE = "advisor"
# Session attribute set by /energy advisor: "on", "off", or "" to follow SOPHON_ADVISOR.
ADVISOR_SWITCH_ATTR = "_advisor_switch"


def _budget_for(state: object, config: AdvisorConfig) -> AdvisorBudget:
    """The session's budget. Caps are re-read from the config each turn; the counts are kept."""
    budget = getattr(state, "_advisor_budget", None)
    if not isinstance(budget, AdvisorBudget):
        budget = AdvisorBudget(max_session=config.max_session, max_turn=config.max_turn)
        state._advisor_budget = budget
    budget.max_session = config.max_session
    budget.max_turn = config.max_turn
    return budget


def _advisor_state(state: object, config: AdvisorConfig) -> SimpleNamespace:
    """The state the advisor's call runs under: its own provider and model, the session's log
    and energy session. The energy gate and the ledger read the same fields as for chat."""
    return SimpleNamespace(
        backend_id=config.provider,
        server_model=config.model,
        params=SimpleNamespace(
            max_new_tokens=ADVICE_MAX_TOKENS, temperature=ADVISOR_TEMPERATURE
        ),
        project_root=getattr(state, "project_root", None),
        memory_session=getattr(state, "memory_session", ""),
        events=getattr(state, "events", None),
        energy=ensure_energy(state),
        _energy_purpose=PURPOSE,
    )


def advisor_complete(
    state: object,
    config: AdvisorConfig,
    messages: list[dict[str, str]],
    on_usage: Callable[[int, int], None] | None = None,
) -> str:
    """One advisor request without tools. Raises AdvisorDeclined when the energy cap stops it.
    on_usage, when given, gets the prompt and completion tokens the reply reports (0 when unknown)."""
    view = _advisor_state(state, config)
    blocked = guard_completion(view, ADVICE_MAX_TOKENS, purpose=PURPOSE)
    if blocked:
        raise AdvisorDeclined(blocked)
    from backend.cancellable import cancel_scope
    from backend.chat_resolve import server_chat_complete

    with cancel_scope(getattr(state, "turn_cancel", None)), model_span(
        view,
        messages=len(messages),
        tools=0,
        max_new_tokens=ADVICE_MAX_TOKENS,
        temperature=ADVISOR_TEMPERATURE,
        request_messages=messages,
    ) as call:
        result = server_chat_complete(
            config.provider,
            model=config.model,
            messages=messages,
            max_new_tokens=ADVICE_MAX_TOKENS,
            temperature=ADVISOR_TEMPERATURE,
            tools=None,
        )
        call.record(result)
    record_completion(view, result, purpose=PURPOSE)
    if on_usage is not None:
        prompt = getattr(result, "prompt_tokens", None)
        completion = getattr(result, "completion_tokens", None)
        on_usage(
            prompt if isinstance(prompt, int) else 0,
            completion if isinstance(completion, int) else 0,
        )
    return str(getattr(result, "text", "") or "")


def suite_advisor(spec: str) -> tuple[AdvisorConfig | None, str]:
    """The advisor a suite runs with, named on its command line as provider:model. It ignores
    SOPHON_ADVISOR and /energy advisor, so a suite's result names the advisor it actually used."""
    config, problem = parse_advisor_model(spec)
    if config is None:
        return None, problem
    if not is_api_backend(config.provider):
        return None, f"{config.provider} is not a hosted API"
    if not provider_api_key(config.provider):
        return None, f"no API key for {config.provider}"
    return config, ""


def advisor_config_for(state: object) -> tuple[AdvisorConfig | None, str]:
    """The advisor this session uses, or None with the reason it cannot run ("" when it is off).

    SOPHON_ADVISOR is the default; /energy advisor on or off overrides it for the session."""
    switch = str(getattr(state, ADVISOR_SWITCH_ATTR, "") or "")
    if switch == "off":
        return None, ""
    env = dict(os.environ)
    if switch == "on":
        env[ADVISOR_ENV] = "on"
    config, problem = parse_advisor_env(env)
    if config is None:
        return None, problem
    if not is_api_backend(config.provider):
        return (
            None,
            f"{ADVISOR_MODEL_ENV} names {config.provider}, which is not a hosted API",
        )
    if not provider_api_key(config.provider):
        return None, f"no API key for {config.provider}"
    return config, ""


def make_advisor(
    state: object, say: Callable[[str], None] | None = None
) -> Advisor | None:
    """The advisor for a turn, or None when the route is off or cannot run. A reason it cannot
    run is said once per session through say, so a misconfigured switch is not silent."""
    config, problem = advisor_config_for(state)
    if config is None:
        _say_once(state, say, problem)
        return None
    budget = _budget_for(state, config)
    return Advisor(
        config, budget, lambda messages: advisor_complete(state, config, messages)
    )


def subagent_advisor(parent_state: object, child_state: object) -> Advisor | None:
    """The advisor for one subagent run: the parent's route and model, and the parent's budget.

    The child's calls are logged under the child's span, but they spend the parent's session and
    turn caps, so delegation cannot buy more advice than the parent turn could."""
    config, _problem = advisor_config_for(parent_state)
    if config is None:
        return None
    budget = _budget_for(parent_state, config)
    return Advisor(
        config,
        budget,
        lambda messages: advisor_complete(child_state, config, messages),
        owns_turns=False,
    )


def _say_once(state: object, say: Callable[[str], None] | None, problem: str) -> None:
    if not problem or say is None or getattr(state, "_advisor_said", "") == problem:
        return
    state._advisor_said = problem
    say(f"(advisor off: {problem})")
