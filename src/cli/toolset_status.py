"""The `/tokens` readout of the tool set a route is offered and what its schemas cost."""

from __future__ import annotations

import textwrap

from harness.gate import Harness
from harness.tools.registry import ListedTool, model_schemas
from harness.toolset import schema_tokens

_WIDTH = 78  # the terminal target is 80 columns


def toolset_status_lines(
    harness: Harness, rows: list[ListedTool], context_window: int | None
) -> list[str]:
    """Lines naming the offered tools and their schema cost, next to the full set for comparison."""
    choice = harness.toolset_choice(context_window)
    offered = model_schemas(harness.filter_schema(rows, context_window=context_window))
    everything = model_schemas(harness.filter_schema(rows))
    name = choice.name if choice is not None else "full"
    reason = choice.reason if choice is not None else "no window given"
    names = [schema.get("function", {}).get("name", "") for schema in offered]
    summary = (
        f"tools: {name} set · {len(offered)} offered, ~{schema_tokens(offered)} tokens "
        f"(full set: {len(everything)}, ~{schema_tokens(everything)})"
    )
    lines = [summary, f"  route {harness.route or '-'}: {reason}"]
    if names:
        lines.extend(
            textwrap.wrap(
                ", ".join(names),
                width=_WIDTH,
                initial_indent="  ",
                subsequent_indent="  ",
            )
        )
    return lines
