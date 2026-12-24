"""Which tool schemas a model route is offered: the core set for a small window, all for a large one.

Pure functions, no I/O. A profile with a `tools:` list is an explicit choice and replaces this
default (harness.gate.Harness.filter_schema). Every offered tool still goes through allows_tool.
"""

from __future__ import annotations

import fnmatch
import json
from dataclasses import dataclass
from typing import Any

from harness.tools.registry import ListedTool

CORE = "core"
FULL = "full"
PROFILE = "profile"
# Shell reads and runs, and the editor reads and proposes. Writes still go through the changeset.
CORE_TOOLS = frozenset(
    {
        "shell_ls",
        "shell_read",
        "shell_cd",
        "shell_exec",
        "editor_read",
        "editor_propose_edit",
    }
)
# Tokens. A local route at or below this window gets the core set unless the config says otherwise.
SMALL_WINDOW = 32768
_KEYS = frozenset({"small_window", "core", "full", "mcp"})


@dataclass(frozen=True)
class ToolSetConfig:
    """`tool_sets:` in harness.yaml. Route fields are globs over backend:model, like assign rows."""

    small_window: int = SMALL_WINDOW
    core_routes: tuple[str, ...] = ()
    full_routes: tuple[str, ...] = ()
    # (route glob, MCP connectors kept in the schema). First matching row wins; "*" keeps all.
    mcp: tuple[tuple[str, tuple[str, ...]], ...] = ()
    problems: tuple[str, ...] = ()


@dataclass(frozen=True)
class ToolSetChoice:
    name: str  # core | full | profile
    reason: str


def parse_toolset_config(raw: object) -> ToolSetConfig:
    """Config from the policy. A bad field is reported in problems and falls back to its default."""
    if raw is None or raw == {}:
        return ToolSetConfig()
    if not isinstance(raw, dict):
        return ToolSetConfig(
            problems=(f"tool_sets: must be a mapping, got {type(raw).__name__}",)
        )
    problems: list[str] = [
        f"tool_sets: unknown key {key!r}" for key in raw if key not in _KEYS
    ]
    window = raw.get("small_window", SMALL_WINDOW)
    if isinstance(window, bool) or not isinstance(window, int) or window <= 0:
        problems.append(
            f"tool_sets.small_window: must be a positive integer, got {window!r}"
        )
        window = SMALL_WINDOW
    core = _route_list(raw.get("core", []), "core", problems)
    full = _route_list(raw.get("full", []), "full", problems)
    mcp = _mcp_rows(raw.get("mcp", {}), problems)
    return ToolSetConfig(window, core, full, mcp, tuple(problems))


def _route_list(value: object, key: str, problems: list[str]) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(
        isinstance(item, str) and item.strip() for item in value
    ):
        problems.append(f"tool_sets.{key}: must be a list of route globs")
        return ()
    return tuple(item.strip().lower() for item in value)


def _mcp_rows(
    value: object, problems: list[str]
) -> tuple[tuple[str, tuple[str, ...]], ...]:
    if not isinstance(value, dict):
        problems.append("tool_sets.mcp: must map route globs to connector lists")
        return ()
    rows: list[tuple[str, tuple[str, ...]]] = []
    for route, connectors in value.items():
        if not isinstance(connectors, list) or not all(
            isinstance(c, str) and c.strip() for c in connectors
        ):
            problems.append(
                f"tool_sets.mcp[{route!r}]: must be a list of connector names"
            )
            continue
        rows.append(
            (str(route).strip().lower(), tuple(c.strip().lower() for c in connectors))
        )
    return tuple(rows)


def _route_matches(route: str, pattern: str) -> bool:
    return bool(route) and fnmatch.fnmatchcase(route.lower(), pattern)


def choose_toolset(
    config: ToolSetConfig, *, route: str, context_window: int | None
) -> ToolSetChoice:
    """The set a route gets. A route listed in full beats one listed in core; an unknown window is full."""
    if any(_route_matches(route, p) for p in config.full_routes):
        return ToolSetChoice(FULL, "route listed in tool_sets.full")
    if any(_route_matches(route, p) for p in config.core_routes):
        return ToolSetChoice(CORE, "route listed in tool_sets.core")
    if context_window is None:
        return ToolSetChoice(FULL, "context window unknown")
    if context_window <= config.small_window:
        return ToolSetChoice(
            CORE, f"window {context_window} <= small_window {config.small_window}"
        )
    return ToolSetChoice(
        FULL, f"window {context_window} > small_window {config.small_window}"
    )


def mcp_connector_allowed(
    config: ToolSetConfig, *, route: str, choice: ToolSetChoice, connector: str
) -> bool:
    """An MCP connector's tools are offered on a route when a tool_sets.mcp row names it.

    Without a row, a full route keeps every connector (unchanged from before) and a core route keeps none.
    """
    for pattern, connectors in config.mcp:
        if _route_matches(route, pattern):
            return "*" in connectors or connector.lower() in connectors
    return choice.name == FULL


def select_tools(
    rows: list[ListedTool], choice: ToolSetChoice, config: ToolSetConfig, *, route: str
) -> list[ListedTool]:
    """Inventory rows kept for a route's choice. Injected tools are kept only by a full set."""
    kept: list[ListedTool] = []
    for row in rows:
        if row.origin == "mcp":
            if mcp_connector_allowed(
                config, route=route, choice=choice, connector=row.connector
            ):
                kept.append(row)
        elif choice.name != CORE or (row.origin == "nexus" and row.name in CORE_TOOLS):
            kept.append(row)
    return kept


def schema_tokens(schemas: list[dict[str, Any]]) -> int:
    """Rough token count of tool schemas: JSON characters over four, the same rule as the agent runtime."""
    chars = sum(len(json.dumps(schema, ensure_ascii=False)) for schema in schemas)
    return max(1, (chars + 3) // 4) if schemas else 0
