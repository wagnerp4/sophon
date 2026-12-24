"""Harbor installed agent that runs Sophon's headless `sophon-cli run` inside a task container.

Harbor owns the container, the logs mount and the verifier. This module only installs Sophon there,
runs one non-interactive session per trial, and reports what the run used. It needs Harbor
(Python 3.12+); the command logic it calls lives in sophon_tb.command and needs nothing extra.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import override

from harbor.agents.installed.base import BaseInstalledAgent, with_prompt_template
from harbor.agents.options import InstalledAgentOptions
from harbor.environments.base import BaseEnvironment
from harbor.models.agent.context import AgentContext
from pydantic import Field

from sophon_tb.command import (
    SHIM_PATH,
    SOPHON_SRC_DIR,
    STREAM_FILE,
    SophonRunSettings,
    build_run_command,
    read_result,
    render_shim,
    split_model_name,
    usage_from_result,
)

RESULT_FILE = "sophon-result.json"
# The checkout this file lives in: integrations/terminal_bench/sophon_tb/agent.py -> repo/src.
_DEFAULT_SOPHON_SRC = Path(__file__).resolve().parents[3] / "src"

# Runs as root once per image. The venv holds only the light dependencies of the headless path:
# Sophon's torch-based stacks are imported lazily and the run never reaches them.
INSTALL_COMMAND = """set -euo pipefail
if ! command -v python3 >/dev/null 2>&1; then
  command -v apt-get >/dev/null 2>&1 || { echo "python3 is missing and apt-get is absent" >&2; exit 1; }
  apt-get update -qq && apt-get install -y -qq python3 python3-venv
fi
python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' \\
  || { echo "Sophon needs Python 3.11 or newer" >&2; exit 1; }
if [ ! -x /installed-agent/venv/bin/python ]; then
  python3 -m venv /installed-agent/venv 2>/dev/null || {
    command -v apt-get >/dev/null 2>&1 || { echo "python3-venv is missing" >&2; exit 1; }
    apt-get update -qq && apt-get install -y -qq python3-venv
    python3 -m venv /installed-agent/venv
  }
fi
/installed-agent/venv/bin/pip install -q "python-dotenv>=1.0.0" "pyyaml>=6.0"
"""


class SophonOptions(InstalledAgentOptions):
    """Agent kwargs (--ak): the run budget, sampling and sandbox. Unknown keys are rejected."""

    max_rounds: int = Field(
        default=10, ge=1, description="Tool rounds before a final answer."
    )
    timeout_s: float = Field(
        default=900.0, gt=0, description="Wall-clock budget per trial."
    )
    command_timeout_s: float = Field(
        default=120.0, gt=0, description="Per shell command."
    )
    max_new_tokens: int = Field(default=1024, ge=1, description="Per model call.")
    temperature: float = Field(default=0.0, ge=0)
    top_p: float = Field(default=1.0, gt=0, le=1)
    sandbox_profile: str = Field(
        default="full", description="Sandbox profile for the shell tools."
    )
    workdir: str = Field(
        default="/app", description="Folder the shell tools start in and stay in."
    )
    sophon_src: str | None = Field(
        default=None,
        description="Host path to Sophon's src/ folder. Default: this checkout.",
    )


class SophonAgent(BaseInstalledAgent):
    """Sophon's headless run as a Harbor installed agent.

    Use with: harbor run -d terminal-bench@2.0 --agent-import-path sophon_tb.agent:SophonAgent
    -m lmstudio/<model> (or ollama/<model>). Point the container at the local server with
    --ae SOPHON_LM_STUDIO_HOST=... (or OLLAMA_HOST=...).
    """

    options_model = SophonOptions

    @staticmethod
    @override
    def name() -> str:
        return "sophon"

    @override
    def get_version_command(self) -> str | None:
        return f"{SHIM_PATH} --version"

    @override
    async def install(self, environment: BaseEnvironment) -> None:
        await self.exec_as_root(environment, command=INSTALL_COMMAND)

    @override
    async def configure(self, environment: BaseEnvironment) -> None:
        """Copy this checkout's src/ and the sophon-cli launcher into the container, every trial."""
        src = self._sophon_src()
        revision = _sophon_revision(src.parent)
        await self.exec_as_root(
            environment,
            command=f"rm -rf {SOPHON_SRC_DIR} && mkdir -p {SOPHON_SRC_DIR} /installed-agent/bin",
        )
        with tempfile.TemporaryDirectory(prefix="sophon-tb-") as temp_dir:
            staged = Path(temp_dir) / "src"
            shutil.copytree(
                src,
                staged,
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".pytest_cache"),
            )
            await environment.upload_dir(staged, SOPHON_SRC_DIR)
            shim = Path(temp_dir) / "sophon-cli"
            shim.write_text(render_shim(revision), encoding="utf-8", newline="\n")
            await environment.upload_file(shim, SHIM_PATH)
        await self.exec_as_root(environment, command=f"chmod 755 {SHIM_PATH}")

    @override
    @with_prompt_template
    async def run(
        self,
        instruction: str,
        environment: BaseEnvironment,
        context: AgentContext,
    ) -> None:
        options = self.options
        if options is None:
            raise ValueError("sophon agent options are missing")
        backend, model = split_model_name(self.model_name)
        settings = SophonRunSettings(
            instruction=instruction,
            backend=backend,
            model=model,
            max_rounds=options.max_rounds,
            timeout_s=options.timeout_s,
            command_timeout_s=options.command_timeout_s,
            max_new_tokens=options.max_new_tokens,
            temperature=options.temperature,
            top_p=options.top_p,
            sandbox_profile=options.sandbox_profile,
            workdir=options.workdir,
        )
        await self.exec_as_agent(environment, command=build_run_command(settings))

    @override
    def populate_context_post_run(self, context: AgentContext) -> None:
        """Report the run's tokens to Harbor and keep the final result beside the event log."""
        stream_path = self.logs_dir / STREAM_FILE
        if not stream_path.is_file():
            return
        result = read_result(stream_path.read_text(encoding="utf-8", errors="replace"))
        if result is None:
            return
        (self.logs_dir / RESULT_FILE).write_text(
            json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        usage = usage_from_result(result)
        context.n_input_tokens = usage["n_input_tokens"]
        context.n_output_tokens = usage["n_output_tokens"]
        context.cost_usd = usage["cost_usd"]
        context.metadata = {**(context.metadata or {}), **usage["metadata"]}

    def _sophon_src(self) -> Path:
        options = self.options
        raw = options.sophon_src if options is not None and options.sophon_src else None
        src = Path(raw).expanduser() if raw else _DEFAULT_SOPHON_SRC
        if not (src / "cli" / "headless_run.py").is_file():
            raise ValueError(
                f"not a Sophon src folder: {src} (pass --ak sophon_src=/path/to/sophon/src)"
            )
        return src.resolve()


def _sophon_revision(repo: Path) -> str:
    """Short commit of the Sophon checkout, with +dirty when it has local changes. Host side."""
    try:
        head = subprocess.run(
            ["git", "-C", str(repo), "rev-parse", "--short=12", "HEAD"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        status = subprocess.run(
            ["git", "-C", str(repo), "status", "--porcelain"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return "unknown"
    if head.returncode != 0 or not head.stdout.strip():
        return "unknown"
    return head.stdout.strip() + ("+dirty" if status.stdout.strip() else "")
