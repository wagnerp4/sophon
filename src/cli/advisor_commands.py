"""/energy advisor: show the advisor route for this session, or switch it on or off for the session."""

from __future__ import annotations

from collections.abc import Callable

from cli.advisor_call import ADVISOR_SWITCH_ATTR, advisor_config_for

USAGE = "usage: /energy advisor [status|on|off|auto]"


def advisor_status_lines(state: object) -> list[str]:
    """One line: whether the advisor is on for this session, and its use so far."""
    config, reason = advisor_config_for(state)
    if config is None:
        return [f"advisor: off ({reason or 'SOPHON_ADVISOR is not on'})"]
    budget = getattr(state, "_advisor_budget", None)
    used = budget.session_used if budget is not None else 0
    line = f"advisor: on, {config.provider}:{config.model}, "
    line += f"{used}/{config.max_session} session calls, {config.max_turn} per turn"
    return [line]


def advisor_command(
    state: object, args: list[str], emit: Callable[[str], None]
) -> None:
    """Handle /energy advisor ARGS. on and off last for this session; auto follows SOPHON_ADVISOR."""
    word = args[0].lower() if args else "status"
    if word in ("on", "off", "auto"):
        setattr(state, ADVISOR_SWITCH_ATTR, "" if word == "auto" else word)
    elif word != "status":
        emit(USAGE)
        return
    for line in advisor_status_lines(state):
        emit(line)
