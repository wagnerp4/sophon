"""What went wrong in failed attempts, in a form a writer or verifier can read in a few kilobytes."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from cli.key_prompt import redact_secrets

MAX_CHECK_CHARS = 1200
MAX_TRANSCRIPT_LINES = 6
MAX_LINE_CHARS = 400


def _clip(text: str, limit: int) -> str:
    clean = redact_secrets(text or "").strip()
    return clean if len(clean) <= limit else clean[:limit] + " [...]"


def _transcript_tail(run_dir: Path, task_id: str, attempt: int) -> list[str]:
    path = run_dir / "transcripts" / f"{task_id}-{attempt}.jsonl"
    if not path.is_file():
        return []
    lines = [
        line for line in path.read_text(encoding="utf-8").splitlines() if line.strip()
    ]
    out: list[str] = []
    for raw in lines[-MAX_TRANSCRIPT_LINES:]:
        try:
            message = json.loads(raw)
        except json.JSONDecodeError:
            continue
        role = str(message.get("role", "?")) if isinstance(message, dict) else "?"
        out.append(
            f"  [{role}] "
            + _clip(json.dumps(message, ensure_ascii=False), MAX_LINE_CHARS)
        )
    return out


def failure_evidence(run_dir: Path, runs: list[dict[str, Any]]) -> str:
    """One block per failed attempt: the stop reason, the checker output and the transcript tail."""
    blocks: list[str] = []
    for run in runs:
        if run.get("passed"):
            continue
        task_id = str(run.get("task_id", ""))
        attempt = int(run.get("attempt", 0) or 0)
        head = (
            f"{task_id} #{attempt}: stop={run.get('stop_reason')} "
            f"check_exit={run.get('check_exit')} error={run.get('error') or '-'}"
        )
        parts = [
            head,
            "checker output:",
            _clip(str(run.get("check_output") or ""), MAX_CHECK_CHARS),
        ]
        tail = _transcript_tail(run_dir, task_id, attempt)
        if tail:
            parts.append("transcript tail:")
            parts.extend(tail)
        blocks.append("\n".join(parts))
    return "\n\n".join(blocks) if blocks else "(no failed attempts)"
