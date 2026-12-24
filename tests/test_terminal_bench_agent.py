"""The Harbor agent: options, install, configure, run and result reporting.

Needs Harbor (Python 3.12+). Without it the whole module is skipped, so CI does not need Harbor.
Environments are fakes; no container is started.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_PACKAGE_ROOT = Path(__file__).resolve().parents[1] / "integrations" / "terminal_bench"
_REPO_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(_PACKAGE_ROOT))

_HAS_HARBOR = importlib.util.find_spec("harbor") is not None

if _HAS_HARBOR:
    from harbor.models.agent.context import AgentContext
    from sophon_tb.agent import INSTALL_COMMAND, RESULT_FILE, SophonAgent
    from sophon_tb.command import (
        SHIM_PATH,
        SOPHON_SRC_DIR,
        SophonRunSettings,
        build_run_command,
    )

_RESULT = {
    "schema": 1,
    "type": "result",
    "status": "completed",
    "exit_code": 0,
    "final_message": "fixed",
    "error": None,
    "rounds": 2,
    "tool_calls": 3,
    "invalid_tool_calls": 0,
    "permission_denials": 0,
    "model_calls": 3,
    "tokens": {"input": 4120, "output": 388, "estimated": True},
    "cost_usd": None,
    "wall_s": 41.7,
}


@unittest.skipUnless(_HAS_HARBOR, "Harbor is not installed")
class SophonAgentTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory(prefix="sophon-tb-test-")
        self.logs_dir = Path(self._temp.name) / "agent"
        self.logs_dir.mkdir()

    def tearDown(self) -> None:
        self._temp.cleanup()

    def _agent(
        self, model_name: str | None = "lmstudio/qwen2.5-coder-7b", **kwargs: object
    ):
        return SophonAgent(
            logs_dir=self.logs_dir,
            model_name=model_name,
            sophon_src=str(_REPO_SRC),
            **kwargs,
        )

    def test_name_and_version_command(self) -> None:
        agent = self._agent()
        self.assertEqual(agent.name(), "sophon")
        self.assertEqual(agent.get_version_command(), f"{SHIM_PATH} --version")

    def test_unknown_kwargs_and_bad_budgets_are_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "Invalid kwargs"):
            self._agent(max_round=5)
        with self.assertRaisesRegex(ValueError, "max_rounds"):
            self._agent(max_rounds=0)

    def test_missing_source_folder_is_a_clear_error(self) -> None:
        agent = SophonAgent(
            logs_dir=self.logs_dir,
            model_name="lmstudio/x",
            sophon_src=str(self.logs_dir / "nowhere"),
        )
        with self.assertRaisesRegex(ValueError, "not a Sophon src folder"):
            asyncio.run(agent.configure(mock.MagicMock()))

    def test_install_runs_the_install_script_as_root(self) -> None:
        agent = self._agent()
        agent.exec_as_root = mock.AsyncMock()  # type: ignore[method-assign]
        asyncio.run(agent.install(mock.MagicMock()))
        agent.exec_as_root.assert_awaited_once()
        self.assertEqual(
            agent.exec_as_root.await_args.kwargs["command"], INSTALL_COMMAND
        )

    def test_configure_uploads_source_and_launcher(self) -> None:
        agent = self._agent()
        agent.exec_as_root = mock.AsyncMock()  # type: ignore[method-assign]
        seen: dict[str, object] = {}

        async def capture_dir(source: Path, target: str) -> None:
            # The staging folder is removed when configure() returns, so read it here.
            seen["files"] = sorted(
                p.relative_to(source).as_posix() for p in Path(source).rglob("*")
            )
            seen["dir_target"] = target

        async def capture_file(source: Path, target: str) -> None:
            seen["shim"] = Path(source).read_text(encoding="utf-8")
            seen["shim_target"] = target

        environment = mock.MagicMock()
        environment.upload_dir = mock.AsyncMock(side_effect=capture_dir)
        environment.upload_file = mock.AsyncMock(side_effect=capture_file)
        asyncio.run(agent.configure(environment))

        self.assertEqual(seen["dir_target"], SOPHON_SRC_DIR)
        self.assertIn("cli/headless_run.py", seen["files"])
        self.assertFalse(any("__pycache__" in name for name in seen["files"]))
        self.assertEqual(seen["shim_target"], SHIM_PATH)
        self.assertIn("cli.headless_run import main", seen["shim"])
        commands = [
            call.kwargs["command"] for call in agent.exec_as_root.await_args_list
        ]
        self.assertTrue(
            any(f"chmod 755 {SHIM_PATH}" in command for command in commands)
        )

    def test_run_builds_the_headless_command_from_options(self) -> None:
        agent = self._agent(
            model_name="ollama/qwen2.5-coder",
            max_rounds=7,
            timeout_s=600,
            workdir="/app/repo",
        )
        agent.exec_as_agent = mock.AsyncMock()  # type: ignore[method-assign]
        context = AgentContext()
        asyncio.run(agent.run("Fix the bug", mock.MagicMock(), context))

        command = agent.exec_as_agent.await_args.kwargs["command"]
        expected = build_run_command(
            SophonRunSettings(
                instruction="Fix the bug",
                backend="ollama",
                model="qwen2.5-coder",
                max_rounds=7,
                timeout_s=600.0,
                workdir="/app/repo",
            )
        )
        self.assertEqual(command, expected)

    def test_run_refuses_a_cloud_model(self) -> None:
        agent = self._agent(model_name="anthropic/claude-sonnet-5-6")
        agent.exec_as_agent = mock.AsyncMock()  # type: ignore[method-assign]
        with self.assertRaisesRegex(ValueError, "cloud API"):
            asyncio.run(agent.run("Fix the bug", mock.MagicMock(), AgentContext()))
        agent.exec_as_agent.assert_not_awaited()

    def test_populate_reports_tokens_and_keeps_the_final_json(self) -> None:
        stream = self.logs_dir / "sophon-stream.jsonl"
        stream.write_text(
            json.dumps({"type": "turn.start", "seq": 1})
            + "\n"
            + json.dumps({"type": "result", **_RESULT})
            + "\n",
            encoding="utf-8",
        )
        agent = self._agent()
        context = AgentContext()
        agent.populate_context_post_run(context)

        self.assertEqual(context.n_input_tokens, 4120)
        self.assertEqual(context.n_output_tokens, 388)
        self.assertIsNone(context.cost_usd)
        self.assertEqual(context.metadata["status"], "completed")
        self.assertTrue(context.metadata["tokens_estimated"])
        saved = json.loads((self.logs_dir / RESULT_FILE).read_text(encoding="utf-8"))
        self.assertEqual(saved["final_message"], "fixed")

    def test_populate_without_a_stream_leaves_context_alone(self) -> None:
        agent = self._agent()
        context = AgentContext()
        agent.populate_context_post_run(context)
        self.assertIsNone(context.n_input_tokens)
        self.assertFalse((self.logs_dir / RESULT_FILE).exists())


if __name__ == "__main__":
    unittest.main()
