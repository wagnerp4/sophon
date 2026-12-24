"""Guards on the tool loop: the round cap, repeated identical calls, and the messages that stand in for calls not run."""

from __future__ import annotations

import json

# Used when SOPHON_TOOL_MAX_ROUNDS is unset. "unlimited" (or 0) restores no cap.
DEFAULT_TOOL_MAX_ROUNDS = 25
# The same call this many times in a row is answered with a corrective message, not run again.
REPEAT_LIMIT = 3
CANCELLED_MESSAGE = (
    "error: cancelled by the user before this tool ran, so it was not run."
)


def tool_max_rounds_from_text(raw: str) -> int | None:
    """SOPHON_TOOL_MAX_ROUNDS. Unset or not a positive number gives the default; unlimited, none
    or 0 gives no cap."""
    text = (raw or "").strip().lower()
    if text in ("unlimited", "inf", "infinite", "none", "0"):
        return None
    try:
        value = int(text)
    except ValueError:
        return DEFAULT_TOOL_MAX_ROUNDS
    return value if value > 0 else DEFAULT_TOOL_MAX_ROUNDS


def call_key(name: str, args: dict[str, object]) -> str:
    """A stable identity for a call: its name and its arguments with keys sorted."""
    return (
        name + "\n" + json.dumps(args, sort_keys=True, ensure_ascii=False, default=str)
    )


class RepeatGuard:
    """Counts identical calls in a row. A call that differs starts the count again."""

    def __init__(self, limit: int = REPEAT_LIMIT) -> None:
        self.limit = limit
        self._key: str | None = None
        self._streak = 0

    def observe(self, name: str, args: dict[str, object]) -> int:
        """Record one call; return how many identical calls in a row it is (1 for the first)."""
        key = call_key(name, args)
        if key == self._key:
            self._streak += 1
        else:
            self._key, self._streak = key, 1
        return self._streak

    def fires(self, streak: int) -> bool:
        """Whether a call with this streak is stopped instead of run."""
        return streak >= self.limit


def repeat_message(name: str, streak: int) -> str:
    return (
        f"error: {name} was called {streak} times in a row with the same arguments, so it was "
        "not run again. Use the result you already have, or change the arguments."
    )


def parse_error_message(name: str, error: str) -> str:
    return (
        f"error: the arguments for {name} could not be read ({error}), so the tool was not run. "
        "Send the call again with its arguments as a JSON object."
    )
