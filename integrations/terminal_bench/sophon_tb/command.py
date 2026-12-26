"""Command line, model mapping and result parsing for the Sophon Harbor agent.

Pure functions only: nothing here imports Harbor, so the unit tests run without Docker or Harbor.
"""

from __future__ import annotations

import json
import shlex
from dataclasses import dataclass, field
from typing import Any

# Paths inside the task container. /logs/agent is the trial's agent directory on the host.
INSTALL_ROOT = "/installed-agent"
SOPHON_SRC_DIR = f"{INSTALL_ROOT}/sophon/src"
VENV_PYTHON = f"{INSTALL_ROOT}/venv/bin/python"
SHIM_PATH = f"{INSTALL_ROOT}/bin/sophon-cli"
AGENT_LOGS_DIR = "/logs/agent"
EVENT_LOG_FILE = "sophon-events.jsonl"
STREAM_FILE = "sophon-stream.jsonl"
STDERR_FILE = "sophon-stderr.txt"

# The headless run has no prompts, so the five eval rules are the whole permission set.
# Each shell_exec still passes the harness circuit breaker and the sandbox profile.
ALLOW_RULES = ("shell_exec", "shell_pwd", "shell_cd", "shell_ls", "shell_read")

LOCAL_BACKENDS = ("lmstudio", "ollama")
# Prefixes that name a cloud API. The headless run offers only local backends, so these fail fast.
CLOUD_PREFIXES = frozenset(
    {
        "openai",
        "anthropic",
        "google",
        "gemini",
        "azure",
        "bedrock",
        "openrouter",
        "groq",
        "mistral",
        "cohere",
        "deepseek",
        "xai",
    }
)
_BACKEND_PREFIXES = {
    "lmstudio": "lmstudio",
    "lm_studio": "lmstudio",
    "ollama": "ollama",
}

# Exit codes of `sophon-cli run`: 0 completed, 1 stopped by a budget. Both end the agent normally,
# so the adapter exits 0 and the verifier still grades the container. 2 and 3 are real failures.
BUDGET_EXIT_CODES = frozenset({0, 1})

# Launcher installed as sophon-cli. Only `run` is offered: the terminal entry point imports
# torch, which a task container does not need.
SHIM_TEMPLATE = """#!/usr/bin/env bash
set -euo pipefail
if [ "${{1:-}}" = "--version" ]; then
  echo "sophon {revision}"
  exit 0
fi
if [ "${{1:-}}" != "run" ]; then
  echo "sophon-cli: only the run command is installed here" >&2
  exit 2
fi
shift
# PYTHONPATH is not inherited: a task's entries would come before the venv's site-packages and
# could shadow its dependencies (a task's yaml.py, say). -P keeps the task folder off sys.path: a
# task may ship its own eval.py or utils.py, which would shadow Sophon's packages of the same name
# when the shell's working folder is /app.
export PYTHONPATH="{src}"
exec "{python}" -P -c 'import sys; from cli.headless_run import main; raise SystemExit(main(sys.argv[1:]))' "$@"
"""


def split_model_name(
    model_name: str | None, default_backend: str = "lmstudio"
) -> tuple[str, str]:
    """Map Harbor's -m value to (backend, model) for `sophon-cli run`.

    "ollama/qwen2.5-coder" and "lmstudio/qwen2.5-coder" pick the backend by prefix. A bare name
    goes to default_backend. LM Studio model ids may contain a slash ("qwen/qwen3-coder"), so a
    slash alone does not mean a provider; only the cloud prefixes in CLOUD_PREFIXES are refused.
    """
    name = (model_name or "").strip()
    if not name:
        raise ValueError(
            "a model is required: pass -m lmstudio/<model> or -m ollama/<model>"
        )
    prefix, sep, rest = name.partition("/")
    if sep and prefix.lower() in CLOUD_PREFIXES:
        raise ValueError(
            f"sophon-cli run offers only local backends; {prefix!r} is a cloud API and is not "
            "supported by this adapter"
        )
    if sep and prefix.lower() in _BACKEND_PREFIXES and rest:
        return _BACKEND_PREFIXES[prefix.lower()], rest
    if default_backend not in LOCAL_BACKENDS:
        raise ValueError(f"unknown default backend {default_backend!r}")
    return default_backend, name


@dataclass(frozen=True)
class SophonRunSettings:
    """Everything that shapes one `sophon-cli run` call. Fixed per trial, so runs reproduce."""

    instruction: str
    backend: str
    model: str
    max_rounds: int = 10
    # Completion checks before a final answer is accepted; 0 turns them off (cli.completion_check).
    completion_checks: int = 2
    # The model's context window: an over-full turn trims older tool results, then stops.
    context_length: int = 32768
    timeout_s: float = 900.0
    command_timeout_s: float = 120.0
    # The cap on one model request. None means the trial's budget (timeout_s): a request may then
    # use all the time left, shortened by the run's margin and by a backend's env override.
    request_timeout_s: float | None = None
    max_new_tokens: int = 2048
    temperature: float = 0.0
    top_p: float = 1.0
    # "full" means no confinement inside the container. The container is the isolation boundary,
    # and the Landlock/bubblewrap layers of workspace-write are often unavailable inside Docker.
    sandbox_profile: str = "full"
    workdir: str = "/app"
    allow: tuple[str, ...] = field(default=ALLOW_RULES)
    # The write_file tool. Off unless the trial asks; passed as on or off either way, so the
    # container never reads a SOPHON_TASK_WRITE_TOOLS default of its own.
    write_tool: bool = False

    def __post_init__(self) -> None:
        if not self.instruction.strip():
            raise ValueError("the task instruction is empty")
        if self.backend not in LOCAL_BACKENDS:
            raise ValueError(
                f"backend must be one of {LOCAL_BACKENDS}, got {self.backend!r}"
            )
        if self.max_rounds < 1:
            raise ValueError("max_rounds must be at least 1")
        if self.completion_checks < 0:
            raise ValueError("completion_checks cannot be negative")
        if self.context_length < 1:
            raise ValueError("context_length must be positive")
        if self.timeout_s <= 0 or self.command_timeout_s <= 0:
            raise ValueError("timeouts must be positive")
        if self.request_timeout_s is not None and self.request_timeout_s <= 0:
            raise ValueError("request_timeout_s must be positive")


def build_run_command(settings: SophonRunSettings) -> str:
    """The shell command that runs one task and keeps the stream and event log in the agent dir.

    The stream holds the events, then the result object as its last line. SOPHON_EVENT_LOG names
    the event log file, so the log survives even if the stream is truncated.
    """
    argv = [
        SHIM_PATH,
        "run",
        # The = form keeps an instruction that starts with "-" from being read as a flag.
        f"--prompt={settings.instruction}",
        "--output-format",
        "stream-json",
        "--backend",
        settings.backend,
        "--model",
        settings.model,
        "--max-rounds",
        str(settings.max_rounds),
        "--completion-checks",
        str(settings.completion_checks),
        "--context-length",
        str(settings.context_length),
        "--timeout-s",
        _number(settings.timeout_s),
        # Passed explicitly so the run's 600 s default per request does not cap a trial's budget.
        "--request-timeout-s",
        _number(
            settings.timeout_s
            if settings.request_timeout_s is None
            else settings.request_timeout_s
        ),
        "--command-timeout-s",
        _number(settings.command_timeout_s),
        "--max-new-tokens",
        str(settings.max_new_tokens),
        "--temperature",
        _number(settings.temperature),
        "--top-p",
        _number(settings.top_p),
        "--sandbox-profile",
        settings.sandbox_profile,
        "--workdir",
        settings.workdir,
        "--write-tool",
        "on" if settings.write_tool else "off",
    ]
    for rule in settings.allow:
        argv += ["--allow", rule]
    quoted = " ".join(shlex.quote(part) for part in argv)
    event_log = shlex.quote(f"{AGENT_LOGS_DIR}/{EVENT_LOG_FILE}")
    stream = shlex.quote(f"{AGENT_LOGS_DIR}/{STREAM_FILE}")
    stderr = shlex.quote(f"{AGENT_LOGS_DIR}/{STDERR_FILE}")
    # Budget exits (0, 1) end the agent normally, but only when the stream holds a result. A
    # Python crash also exits 1 and leaves the stream empty, so it fails here. Exit 0 with no
    # result is a failure too. The traceback goes to STDERR_FILE, since nothing else keeps it.
    return (
        f"SOPHON_EVENT_LOG={event_log} {quoted} > {stream} 2>> {stderr}; rc=$?; "
        f'if [ "$rc" -le 1 ] && [ -s {stream} ]; then exit 0; fi; '
        f'if [ "$rc" -eq 0 ]; then exit 3; fi; exit "$rc"'
    )


def render_shim(revision: str) -> str:
    """The sophon-cli launcher for a given Sophon revision label."""
    return SHIM_TEMPLATE.format(
        revision=_safe_label(revision), src=SOPHON_SRC_DIR, python=VENV_PYTHON
    )


def read_result(stream_text: str) -> dict[str, Any] | None:
    """The result object from a stream-json run: the last line with "type": "result".

    Malformed lines are skipped. A run that stopped before its loop started has only the result.
    """
    found: dict[str, Any] | None = None
    for line in stream_text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        try:
            parsed = json.loads(stripped)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict) and parsed.get("type") == "result":
            found = parsed
    return found


def usage_from_result(result: dict[str, Any]) -> dict[str, Any]:
    """Harbor AgentContext fields from a result object. Cost is None: local backends have none."""
    tokens = result.get("tokens") or {}
    return {
        "n_input_tokens": _int_or_none(tokens.get("input")),
        "n_output_tokens": _int_or_none(tokens.get("output")),
        "cost_usd": None,
        "metadata": {
            "status": result.get("status"),
            "exit_code": result.get("exit_code"),
            "rounds": result.get("rounds"),
            "tool_calls": result.get("tool_calls"),
            "invalid_tool_calls": result.get("invalid_tool_calls"),
            "permission_denials": result.get("permission_denials"),
            "model_calls": result.get("model_calls"),
            "tokens_estimated": (tokens.get("estimated") if tokens else None),
            "wall_s": result.get("wall_s"),
            "error": result.get("error"),
        },
    }


def _number(value: float) -> str:
    return repr(float(value)) if isinstance(value, float) else str(value)


def _int_or_none(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _safe_label(revision: str) -> str:
    """Keep a revision label to characters that are safe inside a double-quoted shell string."""
    kept = "".join(ch for ch in revision if ch.isalnum() or ch in "._-+")
    return kept or "unknown"
