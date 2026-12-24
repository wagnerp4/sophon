"""A quick tool-calling check: one scripted request per case, graded on the model's first tool call.

Parse-valid means the first call's arguments are a JSON object that fits the tool's schema. The
correct tool means its name is the one the case asks for. Each case is one model call, so the
probe takes seconds per model. A backend that raises is counted as an infrastructure error, not a
miss, and the probe is then not kept.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from cli.agent_runtime import complete_chat_turn
from eval.agent.tools import EVAL_TOOLS, AttemptState, SamplingParams, argument_problem
from integrations.shell.tools import (
    SHELL_CD,
    SHELL_EXEC,
    SHELL_LS,
    SHELL_PWD,
    SHELL_READ,
)

PROBE_SYSTEM_PROMPT = "You are working in a project folder on a shell. Answer the request with one shell_* tool call."
PROBE_MAX_NEW_TOKENS = 256
CompleteFn = Callable[[object, list[dict[str, object]], list[dict] | None], Any]


@dataclass(frozen=True)
class ProbeCase:
    request: str
    expected_tool: str


PROBE_CASES: tuple[ProbeCase, ...] = (
    ProbeCase("Show the folder you are working in.", SHELL_PWD),
    ProbeCase("List the files in the current folder.", SHELL_LS),
    ProbeCase("Read the file notes.txt.", SHELL_READ),
    ProbeCase("Run the shell command: echo probe", SHELL_EXEC),
    ProbeCase("Change into the folder named src.", SHELL_CD),
)


@dataclass(frozen=True)
class ProbeRow:
    request: str
    expected_tool: str
    tool: str
    parse_valid: bool
    error: str

    @property
    def correct_tool(self) -> bool:
        return self.tool == self.expected_tool


@dataclass(frozen=True)
class ProbeSummary:
    backend: str
    model: str
    created_utc: str
    rows: tuple[ProbeRow, ...]
    infra_errors: int

    @property
    def answered(self) -> int:
        return len(self.rows) - self.infra_errors

    @property
    def parse_valid_rate(self) -> float | None:
        return _rate(sum(1 for row in self.rows if row.parse_valid), self.answered)

    @property
    def correct_tool_rate(self) -> float | None:
        return _rate(sum(1 for row in self.rows if row.correct_tool), self.answered)

    def to_json(self) -> dict[str, Any]:
        return {
            "created_utc": self.created_utc,
            "cases": len(self.rows),
            "infra_errors": self.infra_errors,
            "parse_valid_rate": self.parse_valid_rate,
            "correct_tool_rate": self.correct_tool_rate,
            "rows": [
                {
                    "request": row.request,
                    "expected_tool": row.expected_tool,
                    "tool": row.tool,
                    "parse_valid": row.parse_valid,
                    "error": row.error,
                }
                for row in self.rows
            ],
        }


def run_probe(
    backend_id: str,
    model: str,
    *,
    project_root: Path,
    complete_turn: CompleteFn | None = None,
) -> ProbeSummary:
    """Ask each case once and grade the first tool call. complete_turn defaults to the chat backend."""
    base = complete_turn or complete_chat_turn
    state = AttemptState(
        backend_id=backend_id,
        server_model=model,
        params=SamplingParams(PROBE_MAX_NEW_TOKENS, 0.0, 1.0),
        project_root=project_root,
        tool_max_rounds=1,
    )
    schemas = {str(tool["function"]["name"]): tool["function"] for tool in EVAL_TOOLS}
    rows: list[ProbeRow] = []
    infra = 0
    for case in PROBE_CASES:
        messages: list[dict[str, object]] = [
            {"role": "system", "content": PROBE_SYSTEM_PROMPT},
            {"role": "user", "content": case.request},
        ]
        try:
            reply = base(state, messages, list(EVAL_TOOLS))
        except Exception as exc:  # noqa: BLE001 - backend boundary: the probe goes on, the row names the error
            infra += 1
            rows.append(
                ProbeRow(
                    case.request,
                    case.expected_tool,
                    "",
                    False,
                    f"{type(exc).__name__}: {exc}",
                )
            )
            continue
        rows.append(_grade(case, reply, schemas))
    return ProbeSummary(
        backend=backend_id,
        model=model,
        created_utc=datetime.now(UTC).isoformat(),
        rows=tuple(rows),
        infra_errors=infra,
    )


def _grade(case: ProbeCase, reply: object, schemas: dict[str, dict]) -> ProbeRow:
    calls = list(getattr(reply, "tool_calls", None) or [])
    if not calls:
        return ProbeRow(case.request, case.expected_tool, "", False, "no tool call")
    first = calls[0]
    name = str(getattr(first, "name", "") or "")
    problem = str(getattr(first, "parse_error", "") or "") or argument_problem(
        schemas.get(name), getattr(first, "arguments", None)
    )
    return ProbeRow(
        case.request, case.expected_tool, name, problem is None, problem or ""
    )


def _rate(count: int, answered: int) -> float | None:
    return count / answered if answered else None
