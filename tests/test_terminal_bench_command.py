"""Command construction, model mapping and result parsing. No Harbor or Docker needed."""

from __future__ import annotations

import json
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

_PACKAGE_ROOT = Path(__file__).resolve().parents[1] / "integrations" / "terminal_bench"
if str(_PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(_PACKAGE_ROOT))

from sophon_tb.command import (
    AGENT_LOGS_DIR,
    ALLOW_RULES,
    EVENT_LOG_FILE,
    SHIM_PATH,
    SOPHON_SRC_DIR,
    SophonRunSettings,
    build_run_command,
    read_result,
    render_shim,
    split_model_name,
    usage_from_result,
)

_RESULT = {
    "schema": 1,
    "type": "result",
    "status": "completed",
    "exit_code": 0,
    "final_message": "done",
    "error": None,
    "rounds": 2,
    "tool_calls": 3,
    "invalid_tool_calls": 0,
    "permission_denials": 1,
    "model_calls": 3,
    "tokens": {"input": 4120, "output": 388, "estimated": False},
    "cost_usd": None,
    "wall_s": 41.7,
}


def _settings(**overrides: object) -> SophonRunSettings:
    base: dict[str, object] = {
        "instruction": "Fix the failing test in tests/test_pagination.py",
        "backend": "lmstudio",
        "model": "qwen2.5-coder-7b",
    }
    base.update(overrides)
    return SophonRunSettings(**base)  # type: ignore[arg-type]


class SplitModelNameTests(unittest.TestCase):
    def test_prefix_selects_local_backend(self) -> None:
        self.assertEqual(
            split_model_name("ollama/qwen2.5-coder"), ("ollama", "qwen2.5-coder")
        )
        self.assertEqual(split_model_name("lmstudio/qwen2.5"), ("lmstudio", "qwen2.5"))
        self.assertEqual(split_model_name("lm_studio/qwen2.5"), ("lmstudio", "qwen2.5"))

    def test_bare_name_uses_lmstudio(self) -> None:
        self.assertEqual(
            split_model_name("qwen2.5-coder-7b"), ("lmstudio", "qwen2.5-coder-7b")
        )

    def test_lm_studio_ids_with_a_slash_are_models(self) -> None:
        self.assertEqual(
            split_model_name("qwen/qwen3-coder"), ("lmstudio", "qwen/qwen3-coder")
        )

    def test_cloud_prefix_is_refused(self) -> None:
        with self.assertRaisesRegex(ValueError, "cloud API"):
            split_model_name("openai/gpt-4o")

    def test_missing_model_is_refused(self) -> None:
        with self.assertRaisesRegex(ValueError, "a model is required"):
            split_model_name("  ")
        with self.assertRaises(ValueError):
            split_model_name(None)


class SettingsTests(unittest.TestCase):
    def test_empty_instruction_is_refused(self) -> None:
        with self.assertRaisesRegex(ValueError, "empty"):
            _settings(instruction="   ")

    def test_unknown_backend_is_refused(self) -> None:
        with self.assertRaisesRegex(ValueError, "backend must be"):
            _settings(backend="openai")

    def test_budgets_must_be_positive(self) -> None:
        with self.assertRaises(ValueError):
            _settings(max_rounds=0)
        with self.assertRaises(ValueError):
            _settings(timeout_s=0)
        with self.assertRaises(ValueError):
            _settings(request_timeout_s=0)
        with self.assertRaises(ValueError):
            _settings(completion_checks=-1)


class BuildRunCommandTests(unittest.TestCase):
    def setUp(self) -> None:
        self.command = build_run_command(_settings(max_rounds=25))

    def test_runs_the_launcher_in_stream_json_mode(self) -> None:
        self.assertIn(f"{SHIM_PATH} run", self.command)
        self.assertIn("--output-format stream-json", self.command)

    def test_budget_and_backend_flags(self) -> None:
        self.assertIn("--backend lmstudio", self.command)
        self.assertIn("--model qwen2.5-coder-7b", self.command)
        self.assertIn("--max-rounds 25", self.command)
        self.assertIn("--completion-checks 2", self.command)
        self.assertIn("--context-length 32768", self.command)

    def test_request_timeout_defaults_to_the_trial_budget(self) -> None:
        command = build_run_command(_settings(timeout_s=1800.0))
        self.assertIn("--request-timeout-s 1800.0 ", command)
        self.assertNotIn("--request-timeout-s 600", command)

    def test_request_timeout_can_be_set_apart_from_the_budget(self) -> None:
        command = build_run_command(
            _settings(timeout_s=1800.0, request_timeout_s=300.0)
        )
        self.assertIn("--request-timeout-s 300.0 ", command)

    def test_completion_checks_can_be_turned_off(self) -> None:
        command = build_run_command(_settings(completion_checks=0))
        self.assertIn("--completion-checks 0", command)
        self.assertIn("--sandbox-profile full", self.command)
        self.assertIn("--workdir /app", self.command)

    def test_fixed_permission_profile_allows_only_eval_rules(self) -> None:
        for rule in ALLOW_RULES:
            self.assertIn(f"--allow {rule}", self.command)
        self.assertEqual(self.command.count("--allow "), len(ALLOW_RULES))

    def test_instruction_is_one_quoted_argument(self) -> None:
        hostile = "--help; rm -rf /; echo $(whoami) 'quoted' \"dq\""
        command = build_run_command(_settings(instruction=hostile))
        self.assertIn(shlex.quote(f"--prompt={hostile}"), command)

    def test_event_log_and_stream_land_in_the_agent_logs_dir(self) -> None:
        self.assertIn(
            f"SOPHON_EVENT_LOG={AGENT_LOGS_DIR}/{EVENT_LOG_FILE}", self.command
        )
        self.assertIn(f"> {AGENT_LOGS_DIR}/sophon-stream.jsonl", self.command)

    def test_stderr_is_kept_in_the_agent_logs_dir(self) -> None:
        self.assertIn(f"2>> {AGENT_LOGS_DIR}/sophon-stderr.txt", self.command)

    def test_exit_codes_decide_pass_or_fail_from_the_stream(self) -> None:
        bash = shutil.which("bash")
        if bash is None:
            self.skipTest("bash is not installed")
        cases = {
            # name: (launcher body, expected exit, expect a traceback in stderr)
            "completed": ('echo \'{"type": "result"}\'\nexit 0\n', 0, False),
            "budget stop": ('echo \'{"type": "result"}\'\nexit 1\n', 0, False),
            "crash with no output": ('echo "Traceback" >&2\nexit 1\n', 1, True),
            "silent exit 0": ("exit 0\n", 3, False),
            "backend failure": ('echo \'{"type": "result"}\'\nexit 3\n', 3, False),
        }
        for name, (body, expected, traceback) in cases.items():
            with self.subTest(case=name), tempfile.TemporaryDirectory() as temp_dir:
                root = Path(temp_dir)
                logs = root / "logs"
                logs.mkdir()
                launcher = root / "sophon-cli"
                launcher.write_text("#!/usr/bin/env bash\n" + body, encoding="utf-8")
                launcher.chmod(0o755)
                command = self.command.replace(SHIM_PATH, str(launcher)).replace(
                    AGENT_LOGS_DIR, str(logs)
                )
                run = subprocess.run(
                    [bash, "-c", command], capture_output=True, text=True, check=False
                )
                self.assertEqual(run.returncode, expected, run.stderr)
                stderr = (logs / "sophon-stderr.txt").read_text(encoding="utf-8")
                self.assertEqual("Traceback" in stderr, traceback)

    def test_command_is_valid_bash(self) -> None:
        bash = shutil.which("bash")
        if bash is None:
            self.skipTest("bash is not installed")
        check = subprocess.run(
            [bash, "-n", "-c", self.command],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(check.returncode, 0, check.stderr)


class RenderShimTests(unittest.TestCase):
    def test_shim_is_valid_bash_and_reports_its_revision(self) -> None:
        shim = render_shim("abc123def456+dirty")
        self.assertIn('echo "sophon abc123def456+dirty"', shim)
        self.assertIn("only the run command is installed", shim)
        bash = shutil.which("bash")
        if bash is None:
            self.skipTest("bash is not installed")
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "sophon-cli"
            path.write_text(shim, encoding="utf-8")
            check = subprocess.run(
                [bash, "-n", str(path)], capture_output=True, text=True, check=False
            )
            self.assertEqual(check.returncode, 0, check.stderr)
            version = subprocess.run(
                [bash, str(path), "--version"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(version.stdout.strip(), "sophon abc123def456+dirty")

    def test_shim_keeps_the_task_folder_off_sys_path(self) -> None:
        self.assertIn(" -P -c ", render_shim("abc123"))

    def test_shim_does_not_inherit_the_task_pythonpath(self) -> None:
        shim = render_shim("abc123")
        self.assertIn(f'export PYTHONPATH="{SOPHON_SRC_DIR}"\n', shim)
        self.assertNotIn("$PYTHONPATH", shim)

    def test_revision_label_is_sanitised(self) -> None:
        shim = render_shim('abc"; rm -rf /; "')
        self.assertIn('echo "sophon abcrm-rf"', shim)


class ReadResultTests(unittest.TestCase):
    def test_last_result_line_wins(self) -> None:
        text = "\n".join(
            [
                json.dumps({"type": "session.start", "seq": 1}),
                json.dumps({"type": "result", "status": "max-rounds"}),
                json.dumps({"type": "result", **_RESULT}),
            ]
        )
        self.assertEqual(read_result(text)["status"], "completed")  # type: ignore[index]

    def test_malformed_and_empty_lines_are_skipped(self) -> None:
        text = '{"type": "result", "status": "error"\n\nnot json\n' + json.dumps(
            _RESULT
        )
        self.assertEqual(read_result(text)["status"], "completed")  # type: ignore[index]

    def test_no_result_line_gives_none(self) -> None:
        self.assertIsNone(read_result('{"type": "turn.start"}\n'))
        self.assertIsNone(read_result(""))


class UsageTests(unittest.TestCase):
    def test_tokens_and_metadata_map_to_harbor_fields(self) -> None:
        usage = usage_from_result(_RESULT)
        self.assertEqual(usage["n_input_tokens"], 4120)
        self.assertEqual(usage["n_output_tokens"], 388)
        self.assertIsNone(usage["cost_usd"])
        self.assertEqual(usage["metadata"]["status"], "completed")
        self.assertEqual(usage["metadata"]["permission_denials"], 1)
        self.assertFalse(usage["metadata"]["tokens_estimated"])

    def test_missing_tokens_stay_none(self) -> None:
        usage = usage_from_result({"status": "error", "error": "backend down"})
        self.assertIsNone(usage["n_input_tokens"])
        self.assertIsNone(usage["n_output_tokens"])
        self.assertIsNone(usage["metadata"]["tokens_estimated"])
        self.assertEqual(usage["metadata"]["error"], "backend down")


if __name__ == "__main__":
    unittest.main()
