from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from backend.openai_compat import ChatCompletionResult
from eval.skills.evidence import failure_evidence
from eval.skills.model_call import ModelRef, complete_with_model, parse_model_ref

_SKILL = "# skill\n"


class ParseModelRefTests(unittest.TestCase):
    def test_backend_and_model_split_on_the_first_colon(self) -> None:
        self.assertEqual(
            parse_model_ref("LMStudio:qwen/qwen3:8b"),
            ModelRef("lmstudio", "qwen/qwen3:8b"),
        )

    def test_missing_parts_are_refused(self) -> None:
        for raw in ("", "anthropic", "anthropic:", ":model", None):
            self.assertIsNone(parse_model_ref(raw), raw)


class EvidenceTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.run_dir = Path(self._tmp.name)
        folder = self.run_dir / "transcripts"
        folder.mkdir()
        lines = [
            {"role": "system", "content": "sys"},
            {"role": "tool", "content": "ls output"},
        ]
        (folder / "write-two-1.jsonl").write_text(
            "\n".join(json.dumps(line) for line in lines) + "\n", encoding="utf-8"
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_only_failed_attempts_are_described(self) -> None:
        runs = [
            {
                "task_id": "write-two",
                "attempt": 1,
                "passed": False,
                "stop_reason": "completed",
                "check_exit": 1,
                "error": None,
                "check_output": "a.txt is one",
            },
            {
                "task_id": "write-two",
                "attempt": 2,
                "passed": True,
                "stop_reason": "completed",
                "check_exit": 0,
                "error": None,
                "check_output": "",
            },
        ]
        text = failure_evidence(self.run_dir, runs)
        self.assertIn("write-two #1: stop=completed check_exit=1", text)
        self.assertIn("a.txt is one", text)
        self.assertIn('[tool] {"role": "tool", "content": "ls output"}', text)
        self.assertNotIn("#2", text)

    def test_no_failures_says_so(self) -> None:
        self.assertEqual(failure_evidence(self.run_dir, []), "(no failed attempts)")


class CompleteWithModelTests(unittest.TestCase):
    def test_api_writer_call_writes_a_ledger_row_under_its_purpose(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env = {"SOPHON_ENERGY_DIR": tmp, "SOPHON_EVENT_LOG": "0"}
            result = ChatCompletionResult(
                text="```markdown\n" + _SKILL + "```",
                prompt_tokens=120,
                completion_tokens=40,
                finish_reason="stop",
            )
            with (
                mock.patch.dict(os.environ, env),
                mock.patch(
                    "backend.chat_resolve.server_chat_complete", return_value=result
                ),
            ):
                reply = complete_with_model(
                    ModelRef("openai", "gpt-test"),
                    [{"role": "user", "content": "hi"}],
                    purpose="skill-writer",
                    project_root=Path(tmp),
                )
            self.assertEqual(reply.input_tokens, 120)
            self.assertFalse(reply.blocked)
            rows = [
                json.loads(line)
                for line in (Path(tmp) / "spend.jsonl").read_text().splitlines()
            ]
            self.assertEqual(rows[-1]["purpose"], "skill-writer")
            self.assertEqual(rows[-1]["output_tokens"], 40)
