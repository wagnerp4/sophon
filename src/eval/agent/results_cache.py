"""Measured agent results per local model and quantization, kept for /setup to read.

One JSON file under .sophon/ in the project root, local to the machine and not committed. Each
entry holds the latest result of each cached suite (smoke and all) for one (backend, model,
quant), with the harness spec that run recorded. Runs with infrastructure errors are not stored:
their pass rate says nothing about the model.
"""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from eval.agent.probe import ProbeSummary
from eval.agent.report import SuiteReport

CACHE_FILENAME = "agent-eval-cache.json"
CACHE_VERSION = 1
CACHED_SUITES = ("smoke", "all")


class CacheError(Exception):
    """The cache file exists but cannot be read or does not have the expected layout."""


@dataclass(frozen=True)
class ModelKey:
    backend: str
    model: str
    quant: str


def cache_path(project_root: Path) -> Path:
    return project_root / ".sophon" / CACHE_FILENAME


def load_cache(path: Path) -> dict[str, Any]:
    """The cache document. A missing file is an empty cache; a damaged one raises CacheError."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return _empty()
    except OSError as exc:
        raise CacheError(f"cannot read {path}: {exc}") from exc
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise CacheError(
            f"{path} is not valid JSON ({exc.msg}); move it aside to start over"
        ) from exc
    if (
        not isinstance(data, dict)
        or data.get("version") != CACHE_VERSION
        or not isinstance(data.get("entries"), list)
    ):
        raise CacheError(f"{path} has an unknown layout; move it aside to start over")
    return data


def find_entry(data: dict[str, Any], key: ModelKey) -> dict[str, Any] | None:
    """The entry for one model and quant, or None when nothing is measured for it."""
    for entry in data["entries"]:
        if _key_of(entry) == key:
            return entry
    return None


def record_report(
    project_root: Path, key: ModelKey, report: SuiteReport, run_dir: Path
) -> str:
    """Store a finished suite and return the line to show. A cache failure is reported, not raised:
    the run itself already succeeded and its results.json is on disk."""
    try:
        return store_suite(cache_path(project_root), key, report, run_dir)
    except (CacheError, OSError) as exc:
        return f"(not cached: {exc})"


def store_suite(path: Path, key: ModelKey, report: SuiteReport, run_dir: Path) -> str:
    """Keep the suite's latest result for this model. Returns one line for the terminal."""
    suite = report.suite.strip().lower()
    if suite not in CACHED_SUITES:
        return f"(not cached: only the smoke and all suites are kept, not {report.suite!r})"
    if report.infra_error_rate > 0:
        return (
            f"(not cached: {report.infra_error_rate:.0%} of attempts failed for "
            "infrastructure reasons, so the pass rate is not a model result)"
        )
    data = load_cache(path)
    _entry_for(data, key)["suites"][suite] = suite_summary(report, run_dir)
    _write_atomic(path, data)
    return f"(cached {suite} for {key.backend}:{key.model} {key.quant} in {path})"


def record_probe(project_root: Path, key: ModelKey, probe: ProbeSummary) -> str:
    """Store a tool-call probe. Like record_report, a failure is shown, not raised."""
    try:
        return store_probe(cache_path(project_root), key, probe)
    except (CacheError, OSError) as exc:
        return f"(not cached: {exc})"


def store_probe(path: Path, key: ModelKey, probe: ProbeSummary) -> str:
    """Keep the latest tool-call probe for this model. A probe with failed calls is not kept."""
    if probe.infra_errors > 0:
        return (
            f"(probe not cached: {probe.infra_errors} of {len(probe.rows)} calls failed "
            "for infrastructure reasons)"
        )
    data = load_cache(path)
    _entry_for(data, key)["probe"] = probe.to_json()
    _write_atomic(path, data)
    return f"(cached tool probe for {key.backend}:{key.model} {key.quant} in {path})"


def suite_summary(report: SuiteReport, run_dir: Path) -> dict[str, Any]:
    """The fields /setup and a reader need, plus the harness spec the run recorded."""
    return {
        "suite": report.suite.strip().lower(),
        "created_utc": report.created_utc,
        "attempts": report.attempts,
        "passes": report.passes,
        "pass_rate": report.pass_rate,
        "pass_interval_95": list(report.pass_interval_95),
        "infra_error_rate": report.infra_error_rate,
        "invalid_call_rate": report.invalid_call_rate,
        "mean_rounds": report.mean_rounds,
        "tokens_per_solved": report.tokens_per_solved,
        "seconds_per_solved": report.seconds_per_solved,
        "tokens_estimated": report.tokens_estimated,
        "run_dir": str(run_dir),
        "harness": report.harness,
    }


def _entry_for(data: dict[str, Any], key: ModelKey) -> dict[str, Any]:
    """The entry for this model and quant, created empty when it is new."""
    entry = find_entry(data, key)
    if entry is None:
        entry = {
            "backend": key.backend,
            "model": key.model,
            "quant": key.quant,
            "suites": {},
            "probe": None,
        }
        data["entries"].append(entry)
    return entry


def _key_of(entry: object) -> ModelKey | None:
    if not isinstance(entry, dict):
        return None
    backend, model, quant = entry.get("backend"), entry.get("model"), entry.get("quant")
    if not all(isinstance(part, str) for part in (backend, model, quant)):
        return None
    return ModelKey(backend, model, quant)


def _empty() -> dict[str, Any]:
    return {"version": CACHE_VERSION, "entries": []}


def _write_atomic(path: Path, data: dict[str, Any]) -> None:
    """Write through a temp file and rename, so a crash never leaves half a cache behind."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=path.parent, prefix=".agent-eval-cache-", suffix=".tmp"
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        os.replace(tmp_name, path)
    except BaseException:
        # Cleanup only: the original error is re-raised below, after the temp file is gone.
        Path(tmp_name).unlink(missing_ok=True)
        raise
