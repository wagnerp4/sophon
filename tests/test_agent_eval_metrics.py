from __future__ import annotations

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from eval.agent.metrics import AttemptTimeout, RunRecord, UsageMeter


def _result(prompt: object, completion: object, text: str = "") -> SimpleNamespace:
    return SimpleNamespace(
        prompt_tokens=prompt, completion_tokens=completion, text=text
    )


class UsageMeterTests(unittest.TestCase):
    def test_sums_reported_usage_and_counts_calls(self) -> None:
        answers = iter([_result(100, 7), _result(130, 3)])
        meter = UsageMeter(lambda state, messages, tools: next(answers), deadline=None)
        meter(None, [{"role": "user", "content": "hi"}], None)
        meter(None, [{"role": "user", "content": "hi"}], None)
        self.assertEqual(meter.model_calls, 2)
        self.assertEqual(meter.input_tokens, 230)
        self.assertEqual(meter.output_tokens, 10)
        self.assertFalse(meter.estimated)

    def test_missing_counts_are_estimated_from_text(self) -> None:
        meter = UsageMeter(
            lambda state, messages, tools: _result(None, None, text="abcdefgh"),
            deadline=None,
        )
        meter(None, [{"role": "user", "content": "abcdefghijkl"}], None)
        self.assertTrue(meter.estimated)
        self.assertGreater(meter.input_tokens, 0)
        self.assertEqual(meter.output_tokens, 2)  # 8 characters, about 4 per token

    def test_deadline_passed_raises_before_calling_the_backend(self) -> None:
        calls: list[int] = []

        def backend(state: object, messages: list, tools: object) -> object:
            calls.append(1)
            return _result(1, 1)

        meter = UsageMeter(backend, deadline=10.0, clock=lambda: 11.0)
        with self.assertRaises(AttemptTimeout):
            meter(None, [], None)
        self.assertEqual(calls, [])
        self.assertEqual(meter.model_calls, 0)

    def test_backend_exception_is_marked_and_re_raised(self) -> None:
        def backend(state: object, messages: list, tools: object) -> object:
            raise ConnectionError("down")

        meter = UsageMeter(backend, deadline=None)
        with self.assertRaises(ConnectionError):
            meter(None, [], None)
        self.assertTrue(meter.backend_failed)


class RunRecordTests(unittest.TestCase):
    def test_to_json_holds_every_field_and_is_plain_data(self) -> None:
        record = RunRecord(
            task_id="t",
            attempt=2,
            passed=True,
            stop_reason="completed",
            infra_error=False,
            error=None,
            rounds=1,
            tool_calls=1,
            invalid_tool_calls=0,
            permission_denials=0,
            model_calls=2,
            input_tokens=10,
            output_tokens=3,
            tokens_estimated=False,
            wall_s=1.5,
            check_exit=0,
            check_output="",
        )
        data = record.to_json()
        self.assertEqual(data["task_id"], "t")
        self.assertEqual(data["attempt"], 2)
        self.assertIsNone(data["workdir"])
        self.assertEqual(data["extra"], {})


if __name__ == "__main__":
    unittest.main()
