"""How much a permission request can change, from what the harness already knows.

The level is conservative: anything not known to be a local, undoable edit inside the workspace
is the higher level, and an unknown fact is reported as unknown, never as safe.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from harness.approval import RISK_HIGH, RISK_UNDOABLE, path_in_workspace

# Tools whose call only proposes a change that the human accepts or rejects, inside the project.
EDIT_TOOLS: dict[str, str] = {
    "editor_propose_edit": "reject or undo the batch in the editor Review tab",
    "memory_propose": "reject the proposal in the memory review",
}


@dataclass(frozen=True)
class RiskAssessment:
    risk: str
    in_project: bool | None  # None when the target is unknown
    undo: str  # how to undo, empty when the call cannot be undone from the app
    network: bool | None  # None when unknown


def assess_risk(tool: str, *, target: Path | None, workspace: Path) -> RiskAssessment:
    """The risk level of one tool call. Shell, network, VM and unknown tools are the higher level."""
    in_project = None if target is None else path_in_workspace(target, workspace)
    undo = EDIT_TOOLS.get(tool)
    if undo is None or target is None or not in_project:
        # Unknown tool, shell command, VM or network tool, or a target outside the project.
        return RiskAssessment(RISK_HIGH, in_project=in_project, undo="", network=None)
    return RiskAssessment(RISK_UNDOABLE, in_project=True, undo=undo, network=False)
