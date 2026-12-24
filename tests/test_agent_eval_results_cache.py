from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from cli.setup_recommend import server_quant_label
from eval.agent.metrics import STOP_COMPLETED, RunRecord
from eval.agent.report import summarize
from eval.agent.results_cache import (
    CacheError,
    ModelKey,
    cache_path,
    find_entry,
    load_cache,
    record_report,
)

_HARNESS = {
    "model": {"backend": "lmstudio", "name": "fake/model"},
    "sophon_commit": "abc",
}
_KEY = ModelKey("lmstudio", "qwen-8b-q4", "q4")


def _record(
    task_id: str, attempt: int, *, passed: bool, infra: bool = False
) -> RunRecord:
    return RunRecord(
        task_id=task_id,
        attempt=attempt,
        passed=passed,
        stop_reason=STOP_COMPLETED,
        infra_error=infra,
        error=None,
        rounds=2,
        tool_calls=3,
        invalid_tool_calls=0,
        permission_denials=0,
        model_calls=2,
        input_tokens=100,
        output_tokens=20,
        tokens_estimated=False,
        wall_s=4.0,
        check_exit=0 if passed else 1,
        check_output="",
    )


def _report(suite: str, passes: int, attempts: int, *, infra: int = 0):
    records = [
        _record("task-a", index, passed=index < passes, infra=index < infra)
        for index in range(attempts)
    ]
    return summarize(suite, "2026-12-24T10:00:00+00:00", _HARNESS, [], records)


class ResultsCacheTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.path = cache_path(self.root)
        self.run_dir = self.root / "exps" / "run-1"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_cache_lives_under_the_project_sophon_folder(self) -> None:
        self.assertEqual(self.path, self.root / ".sophon" / "agent-eval-cache.json")

    def test_smoke_result_is_stored_with_its_harness_spec(self) -> None:
        line = record_report(self.root, _KEY, _report("smoke", 4, 5), self.run_dir)
        self.assertIn("cached smoke", line)
        entry = find_entry(load_cache(self.path), _KEY)
        assert entry is not None
        smoke = entry["suites"]["smoke"]
        self.assertEqual(smoke["passes"], 4)
        self.assertEqual(smoke["attempts"], 5)
        self.assertAlmostEqual(smoke["pass_rate"], 0.8)
        self.assertEqual(smoke["harness"], _HARNESS)
        self.assertEqual(smoke["run_dir"], str(self.run_dir))
        self.assertEqual(smoke["created_utc"], "2026-12-24T10:00:00+00:00")

    def test_a_newer_run_replaces_the_suite_and_keeps_the_other_suite(self) -> None:
        record_report(self.root, _KEY, _report("all", 9, 10), self.run_dir)
        record_report(self.root, _KEY, _report("smoke", 2, 5), self.run_dir)
        record_report(self.root, _KEY, _report("smoke", 5, 5), self.run_dir)
        entry = find_entry(load_cache(self.path), _KEY)
        assert entry is not None
        self.assertEqual(entry["suites"]["smoke"]["passes"], 5)
        self.assertEqual(entry["suites"]["all"]["passes"], 9)
        self.assertEqual(len(load_cache(self.path)["entries"]), 1)

    def test_each_quantization_of_a_model_has_its_own_entry(self) -> None:
        other = ModelKey("lmstudio", "qwen-8b-q8", "q8")
        record_report(self.root, _KEY, _report("smoke", 5, 5), self.run_dir)
        record_report(self.root, other, _report("smoke", 1, 5), self.run_dir)
        data = load_cache(self.path)
        self.assertEqual(len(data["entries"]), 2)
        self.assertEqual(find_entry(data, other)["suites"]["smoke"]["passes"], 1)

    def test_suites_other_than_smoke_and_all_are_not_kept(self) -> None:
        line = record_report(
            self.root, _KEY, _report("bugfix-pagination", 3, 3), self.run_dir
        )
        self.assertIn("not cached", line)
        self.assertFalse(self.path.exists())

    def test_runs_with_infrastructure_errors_are_not_kept(self) -> None:
        line = record_report(
            self.root, _KEY, _report("smoke", 1, 5, infra=2), self.run_dir
        )
        self.assertIn("not cached", line)
        self.assertIn("infrastructure", line)
        self.assertFalse(self.path.exists())

    def test_a_damaged_cache_is_reported_and_left_untouched(self) -> None:
        self.path.parent.mkdir(parents=True)
        self.path.write_text("{not json", encoding="utf-8")
        line = record_report(self.root, _KEY, _report("smoke", 5, 5), self.run_dir)
        self.assertIn("not valid JSON", line)
        self.assertEqual(self.path.read_text(encoding="utf-8"), "{not json")

    def test_an_unknown_layout_is_refused(self) -> None:
        self.path.parent.mkdir(parents=True)
        self.path.write_text(
            json.dumps({"version": 99, "entries": []}), encoding="utf-8"
        )
        with self.assertRaises(CacheError):
            load_cache(self.path)

    def test_a_missing_cache_reads_as_empty(self) -> None:
        data = load_cache(self.path)
        self.assertEqual(data["entries"], [])
        self.assertIsNone(find_entry(data, _KEY))

    def test_no_temp_files_are_left_behind(self) -> None:
        record_report(self.root, _KEY, _report("smoke", 5, 5), self.run_dir)
        leftovers = [
            p.name for p in self.path.parent.iterdir() if p.name != self.path.name
        ]
        self.assertEqual(leftovers, [])


class ServerQuantLabelTests(unittest.TestCase):
    def test_quantization_is_read_from_the_model_name(self) -> None:
        self.assertEqual(server_quant_label("qwen2.5-7b-instruct-q4_k_m"), "q4")
        self.assertEqual(server_quant_label("llama-3-8b-q8_0"), "q8")

    def test_a_name_without_a_quant_marker_is_server_gguf(self) -> None:
        self.assertEqual(server_quant_label("mistral-7b-instruct"), "server-gguf")
        self.assertEqual(server_quant_label("model-fp16"), "server-gguf")


if __name__ == "__main__":
    unittest.main()
