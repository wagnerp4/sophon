#!/usr/bin/env python3
"""Run Sophon and other agents on the same Terminal-Bench tasks with the same local model.

Steps, in this order: check, oracle, smoke, run, report. Each agent gets the same model server,
context window, output limit, temperature and time per task. Needs Docker and Harbor; see
docs/integrations/terminal-bench/compare-agents.md. Standard library only.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import statistics
import subprocess
import sys
import urllib.error
import urllib.request
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

PACKAGE_ROOT = Path(__file__).resolve().parents[1]

# Chosen by rule before any result was seen, so the set favours no agent: difficulty easy or
# medium, expert estimate of 30 minutes or less, 1 CPU, 2 GB, agent limit of 1800 s or less. All
# easy ones, and 7 of the medium ones by random.Random(0).sample over the sorted names.
TASKS = (
    "fix-git",
    "prove-plus-comm",
    "cobol-modernization",
    "code-from-image",
    "hf-model-inference",
    "nginx-request-logging",
    "openssl-selfsigned-cert",
    "pytorch-model-cli",
    "pytorch-model-recovery",
    "vulnerable-secret",
)
AGENTS = ("sophon", "terminus-2", "opencode", "pi")
DEFAULT_AGENTS = "sophon,terminus-2,opencode"
# Pinned, so a resumed or repeated run uses the same programs.
OPENCODE_VERSION = "1.19.6"
PI_VERSION = "1.12.0"
# Sophon keeps 30 s of its own budget for its result, so it needs to end only just before Harbor.
REPORT_MARGIN_S = 10
# The time limit is what ends a run. No agent is stopped by a turn limit that others do not have.
TURNS = 500
API_KEY_NAME = "OPENAI_API_KEY"


@dataclass(frozen=True)
class Settings:
    """What every agent in a comparison shares."""

    model: str
    host_url: str  # the model server as this computer reaches it
    container_url: str  # the same server as a task container reaches it
    context: int
    max_output: int
    timeout_s: int
    jobs_dir: Path
    compose: str | None = None


def agent_config(name: str, settings: Settings) -> dict[str, Any]:
    """One entry of Harbor's "agents" list."""
    shared: dict[str, Any] = {
        "override_timeout_sec": settings.timeout_s,
        "override_setup_timeout_sec": 900,
    }
    if name == "sophon":
        return shared | {
            "name": "sophon_tb.agent:SophonAgent",
            "model_name": f"lmstudio/{settings.model}",
            "env": {"SOPHON_LM_STUDIO_HOST": settings.container_url},
            "kwargs": {
                "max_rounds": TURNS,
                "timeout_s": settings.timeout_s - REPORT_MARGIN_S,
                "max_new_tokens": settings.max_output,
                "context_length": settings.context,
                "temperature": 0.0,
                "write_tool": True,
            },
        }
    if name == "terminus-2":  # its loop runs on this computer, not in the container
        return shared | {
            "name": "terminus-2",
            "model_name": f"openai/{settings.model}",
            "base_url": settings.host_url,
            "model_api_key_name": API_KEY_NAME,
            "kwargs": {
                "temperature": 0,
                "max_turns": TURNS,
                "suppress_max_turns_warning": True,
                "llm_call_kwargs": {"max_tokens": settings.max_output},
                "model_info": {
                    "max_input_tokens": settings.context,
                    "max_output_tokens": settings.max_output,
                    "input_cost_per_token": 0,
                    "output_cost_per_token": 0,
                },
            },
        }
    if name == "opencode":
        limits = {"context": settings.context, "output": settings.max_output}
        provider = {
            "npm": "@ai-sdk/openai-compatible",
            "options": {"baseURL": settings.container_url, "apiKey": "local"},
            "models": {settings.model: {"limit": limits, "tool_call": True}},
        }
        return shared | {
            "name": "opencode",
            "model_name": f"local/{settings.model}",
            "kwargs": {
                "version": OPENCODE_VERSION,
                "disable_web_search": True,
                "opencode_config": {
                    "provider": {"local": provider},
                    "agent": {"build": {"temperature": 0}},
                },
            },
        }
    if name == "pi":
        return shared | {
            "name": "pi",
            "model_name": f"openai/{settings.model}",
            "base_url": settings.container_url,
            "model_api_key_name": API_KEY_NAME,
            "kwargs": {
                "version": PI_VERSION,
                "model_api": "openai-completions",
                "max_turns": TURNS,
                "max_output_tokens": settings.max_output,
                "context_window": settings.context,
            },
        }
    raise ValueError(f"unknown agent {name!r}; choose from {', '.join(AGENTS)}")


def job_config(
    job_name: str,
    agents: Iterable[dict[str, Any]],
    tasks: Iterable[str],
    settings: Settings,
    attempts: int = 1,
) -> dict[str, Any]:
    """A Harbor job that runs one trial at a time, because the model server has one slot."""
    return {
        "job_name": job_name,
        "jobs_dir": str(settings.jobs_dir),
        "n_samples": attempts,
        "n_concurrent_trials": 1,
        "environment": {
            "type": "docker",
            "override_cpus": 2,
            "override_memory_mb": 4096,
            "extra_docker_compose": [settings.compose] if settings.compose else [],
        },
        "agents": list(agents),
        "datasets": [
            {"name": "terminal-bench", "version": "2.0", "task_names": list(tasks)}
        ],
    }


def trial_rows(job_dir: Path) -> list[dict[str, Any]]:
    """What each finished trial of a job says: agent, task, solved, tokens, seconds, out of time."""
    rows = []
    for path in sorted(job_dir.glob("*/result.json")):
        trial = json.loads(path.read_text(encoding="utf-8"))
        rewards = (trial.get("verifier_result") or {}).get("rewards") or {}
        used = trial.get("agent_result") or {}
        phase = trial.get("agent_execution") or {}
        error = (trial.get("exception_info") or {}).get("exception_type")
        status = (used.get("metadata") or {}).get("status")
        rows.append(
            {
                "agent": trial["agent_info"]["name"],
                "task": trial["task_name"],
                "graded": "reward" in rewards,
                "solved": rewards.get("reward") == 1,
                "tokens": (used.get("n_input_tokens") or 0)
                + (used.get("n_output_tokens") or 0),
                "seconds": _seconds(phase.get("started_at"), phase.get("finished_at")),
                # Sophon ends itself just before the limit, so Harbor sees no timeout.
                "late": error == "AgentTimeoutError" or status == "timeout",
            }
        )
    return rows


def report(rows: list[dict[str, Any]]) -> str:
    """Two Markdown tables: totals for each agent, then the result of each task."""
    if not rows:
        return "No finished trials yet."
    agents = sorted({row["agent"] for row in rows})
    lines = [
        "| Agent | Solved | Not graded | Ran out of time | Median time | Tokens |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for agent in agents:
        mine = [row for row in rows if row["agent"] == agent]
        times = [row["seconds"] for row in mine if row["seconds"] is not None]
        median = f"{statistics.median(times):.0f} s" if times else "-"
        late = sum(row["late"] for row in mine)
        lines.append(
            f"| {agent} | {sum(row['solved'] for row in mine)} of {len(mine)} "
            f"| {sum(not row['graded'] for row in mine)} | {late} | {median} "
            f"| {sum(row['tokens'] for row in mine):,} |"
        )
    lines += [
        "",
        f"| Task | {' | '.join(agents)} |",
        f"| --- |{' --- |' * len(agents)}",
    ]
    for task in sorted({row["task"] for row in rows}):
        cells = []
        for agent in agents:
            found = [r for r in rows if (r["task"], r["agent"]) == (task, agent)]
            solved = sum(row["solved"] for row in found)
            cells.append(f"{solved}/{len(found)}" if found else "-")
        lines.append(f"| {task} | {' | '.join(cells)} |")
    return "\n".join(lines)


def solvable_tasks(job_dir: Path) -> list[str]:
    """The tasks whose own reference solution passed on this computer."""
    return sorted({row["task"] for row in trial_rows(job_dir) if row["solved"]})


def check(settings: Settings) -> list[str]:
    """Problems that would spoil a run. An empty list means it can start."""
    docker = subprocess.run(["docker", "info"], capture_output=True, check=False)
    if docker.returncode != 0:
        return ["Docker is not running."]
    try:
        with urllib.request.urlopen(f"{settings.host_url}/models", timeout=10) as reply:
            names = [model["id"] for model in json.load(reply)["data"]]
    except (OSError, ValueError, KeyError) as error:
        return [f"No model server at {settings.host_url}: {error}"]
    if settings.model not in {n.removesuffix(":latest") for n in names} | set(names):
        return [
            f"The server does not list {settings.model!r}. It has: {', '.join(names)}"
        ]
    problems = []
    network = ["--network", "sophon-model"] if settings.compose else []
    probe = ["wget", "-qO-", "-T", "10", f"{settings.container_url}/models"]
    inside = subprocess.run(
        ["docker", "run", "--rm", *network, "alpine", *probe],
        capture_output=True,
        check=False,
    )
    if inside.returncode != 0:
        problems.append(f"A container cannot reach {settings.container_url}.")
    # A server with a smaller window than asked for cuts the prompt without a word. It then
    # reports fewer tokens than were sent.
    sent = (settings.context - settings.max_output) * 9 // 10
    try:
        seen = _prompt_tokens(settings, "word " * sent)
    except (OSError, ValueError, KeyError) as error:
        problems.append(f"The server refused a prompt of {sent} tokens: {error}")
    else:
        if seen < sent * 9 // 10:
            problems.append(
                f"The server read {seen} of {sent} tokens. Its context is too small."
            )
    return problems


def _prompt_tokens(settings: Settings, text: str) -> int:
    body = {
        "model": settings.model,
        "messages": [{"role": "user", "content": text}],
        "max_tokens": 1,
    }
    request = urllib.request.Request(
        f"{settings.host_url}/chat/completions",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=900) as reply:
        return int(json.load(reply)["usage"]["prompt_tokens"])


def _seconds(start: str | None, end: str | None) -> float | None:
    from datetime import datetime

    if not start or not end:
        return None
    first, last = (datetime.fromisoformat(t) for t in (start, end))
    return (last - first).total_seconds()


def run_harbor(harbor: str, config: dict[str, Any]) -> int:
    """Start the job, or carry on with it when its folder is already there."""
    job_dir = Path(config["jobs_dir"]) / config["job_name"]
    job_dir.parent.mkdir(parents=True, exist_ok=True)
    if (job_dir / "config.json").is_file():
        print(f"Carrying on with {job_dir}")
        argv = [harbor, "job", "resume", "-p", str(job_dir)]
    else:
        path = job_dir.parent / f"{config['job_name']}.config.json"
        path.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
        argv = [harbor, "run", "-c", str(path), "-y"]
    env = os.environ | {"PYTHONPATH": str(PACKAGE_ROOT), API_KEY_NAME: "local"}
    if platform.system() == "Darwin":
        # The task images exist for Intel only, and a sleeping Mac would stop the run.
        env["DOCKER_DEFAULT_PLATFORM"] = "linux/amd64"
        argv = ["caffeinate", "-i", *argv]
    return subprocess.run(argv, env=env, check=False).returncode


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("step", choices=("check", "oracle", "smoke", "run", "report"))
    parser.add_argument(
        "--model", required=True, help="name as the model server lists it"
    )
    parser.add_argument("--host-url", default="http://127.0.0.1:11434/v1")
    parser.add_argument(
        "--container-url", default="http://host.docker.internal:11434/v1"
    )
    parser.add_argument(
        "--agents", default=DEFAULT_AGENTS, help=f"from {', '.join(AGENTS)}"
    )
    parser.add_argument("--tasks", default=",".join(TASKS))
    parser.add_argument("--attempts", type=int, default=1, help="per task, for run")
    parser.add_argument("--context", type=int, default=65536)
    parser.add_argument("--max-output", type=int, default=8192)
    parser.add_argument(
        "--timeout-s", type=int, default=1800, help="per task and agent"
    )
    parser.add_argument(
        "--jobs-dir", type=Path, default=Path.home() / "sophon-tb" / "compare"
    )
    parser.add_argument(
        "--compose", help="extra compose file, to join a model server's network"
    )
    parser.add_argument(
        "--harbor",
        default=str(Path.home() / "sophon-tb" / "harbor-venv" / "bin" / "harbor"),
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    settings = Settings(
        model=args.model,
        host_url=args.host_url.rstrip("/"),
        container_url=args.container_url.rstrip("/"),
        context=args.context,
        max_output=args.max_output,
        timeout_s=args.timeout_s,
        jobs_dir=args.jobs_dir.expanduser(),
        compose=args.compose,
    )
    label = "".join(ch if ch.isalnum() or ch in ".-" else "-" for ch in args.model)
    tasks = [name for name in args.tasks.split(",") if name]
    if args.step == "report":
        print(report(trial_rows(settings.jobs_dir / f"{label}-run")))
        return 0
    if args.step != "check" and shutil.which(args.harbor) is None:
        print(f"Harbor is not at {args.harbor}. Pass --harbor.", file=sys.stderr)
        return 2
    if args.step == "oracle":
        config = job_config("oracle", [{"name": "oracle"}], tasks, settings)
        code = run_harbor(args.harbor, config)
        print(
            "Solvable here:",
            ", ".join(solvable_tasks(settings.jobs_dir / "oracle")) or "none",
        )
        return code
    problems = check(settings)
    for problem in problems:
        print(f"Problem: {problem}", file=sys.stderr)
    if problems or args.step == "check":
        print("Not ready." if problems else "Ready.")
        return 1 if problems else 0
    solvable = solvable_tasks(settings.jobs_dir / "oracle")
    tasks = [name for name in tasks if name in solvable]
    if not tasks:
        print("No task has a passing reference solution. Run the oracle step first.")
        return 1
    agents = [agent_config(name, settings) for name in args.agents.split(",")]
    if args.step == "smoke":
        tasks = tasks[:1]
    name = f"{label}-{args.step}"
    code = run_harbor(
        args.harbor, job_config(name, agents, tasks, settings, args.attempts)
    )
    print(report(trial_rows(settings.jobs_dir / name)))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
