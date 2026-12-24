from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from backend.openai_compat import ChatCompletionResult, ToolCall
from cli.setup_recommend import (
    DeviceSnapshot,
    SetupCombo,
    attach_measures,
    format_setup_table,
    rank_combos,
)
from eval.agent.metrics import STOP_COMPLETED, RunRecord
from eval.agent.probe import ProbeSummary, run_probe
from eval.agent.report import summarize
from eval.agent.results_cache import (
    ModelKey,
    cache_path,
    load_cache,
    record_probe,
    record_report,
)

_PROBE_TOOLS = {
    "Show the folder you are working in.": ("shell_pwd", {}),
    "List the files in the current folder.": ("shell_ls", {}),
    "Read the file notes.txt.": ("shell_read", {"path": "notes.txt"}),
    "Run the shell command: echo probe": ("shell_exec", {"command": "echo probe"}),
    "Change into the folder named src.": ("shell_cd", {"path": "src"}),
}


def _combo(
    model: str,
    *,
    backend: str = "lmstudio",
    quant: str = "q4",
    disk_local: bool = True,
    params_b: float | None = 8.0,
    score: float = 100.0,
    smoke: float | None = None,
    valid: float | None = None,
) -> SetupCombo:
    return SetupCombo(
        backend=backend,
        model_id=model,
        quant=quant,
        cli_quant="none",
        ctx=8192,
        model_max_ctx=8192,
        params_b=params_b,
        tok_s=20.0,
        tok_s_source="est",
        disk_bytes=None,
        disk_local=disk_local,
        vram_weights_gb=4.0,
        vram_kv_gb=0.5,
        vram_need_gb=4.5,
        headroom_gb=2.0,
        fits=True,
        tools=True,
        missing_deps=(),
        download_hint="",
        cpu_offload=False,
        score=score,
        smoke_pass_rate=smoke,
        tool_valid_rate=valid,
    )


def _legacy_order(pool: list[SetupCombo]) -> list[str]:
    """The ranking before measured results existed: local, parameters known, score."""
    ranked = sorted(
        pool,
        key=lambda row: (row.disk_local, row.params_b is not None, row.score),
        reverse=True,
    )
    return [row.model_id for row in ranked]


def _device() -> DeviceSnapshot:
    return DeviceSnapshot(
        cuda=False,
        gpu_name="",
        vram_total_bytes=0,
        vram_free_bytes=0,
        ram_total_bytes=0,
        ram_avail_bytes=0,
        disk_free_bytes=0,
        bitsandbytes_ok=False,
        default_quant="none",
        recommended_device="cpu",
    )


class RankingTests(unittest.TestCase):
    def test_without_measurements_the_order_is_the_speed_order(self) -> None:
        pool = [
            _combo("a", score=10.0),
            _combo("b", score=50.0, disk_local=False),
            _combo("c", score=40.0, params_b=None),
            _combo("d", score=60.0),
            _combo("e", score=5.0),
        ]
        self.assertEqual(
            [row.model_id for row in rank_combos(pool)], _legacy_order(pool)
        )

    def test_a_measured_model_outranks_a_faster_unmeasured_one(self) -> None:
        fast = _combo("fast", score=90.0)
        tested = _combo("tested", score=10.0, smoke=0.8)
        self.assertEqual(
            [row.model_id for row in rank_combos([fast, tested])], ["tested", "fast"]
        )

    def test_a_download_still_ranks_below_a_local_model_however_it_measures(
        self,
    ) -> None:
        local = _combo("local", score=10.0)
        download = _combo(
            "download", score=99.0, disk_local=False, smoke=1.0, valid=1.0
        )
        self.assertEqual(
            [row.model_id for row in rank_combos([download, local])],
            ["local", "download"],
        )

    def test_smoke_pass_rate_orders_measured_models_then_validity_breaks_ties(
        self,
    ) -> None:
        pool = [
            _combo("low", smoke=0.2, valid=1.0),
            _combo("high-invalid", smoke=0.8, valid=0.4),
            _combo("high-valid", smoke=0.8, valid=0.9),
        ]
        self.assertEqual(
            [row.model_id for row in rank_combos(pool)],
            ["high-valid", "high-invalid", "low"],
        )

    def test_a_probe_alone_is_enough_to_count_as_measured(self) -> None:
        probed = _combo("probed", score=1.0, valid=0.6)
        plain = _combo("plain", score=99.0)
        self.assertEqual(
            [row.model_id for row in rank_combos([plain, probed])], ["probed", "plain"]
        )


class AttachTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _cache_with(self, key: ModelKey, passes: int) -> dict:
        records = [
            RunRecord(
                task_id="t",
                attempt=index + 1,
                passed=index < passes,
                stop_reason=STOP_COMPLETED,
                infra_error=False,
                error=None,
                rounds=1,
                tool_calls=1,
                invalid_tool_calls=0,
                permission_denials=0,
                model_calls=1,
                input_tokens=1,
                output_tokens=1,
                tokens_estimated=False,
                wall_s=1.0,
                check_exit=0,
                check_output="",
            )
            for index in range(5)
        ]
        report = summarize("smoke", "2026-12-24T10:00:00+00:00", {}, [], records)
        record_report(self.root, key, report, self.root / "run")
        return load_cache(cache_path(self.root))

    def test_the_cached_smoke_result_lands_on_the_matching_local_model(self) -> None:
        data = self._cache_with(ModelKey("lmstudio", "qwen", "q4"), passes=4)
        matching = _combo("qwen", smoke=None)
        other_quant = _combo("qwen", quant="q8")
        download = _combo("qwen", backend="hf")
        attach_measures([matching, other_quant, download], data)
        self.assertAlmostEqual(matching.smoke_pass_rate, 0.8)
        self.assertEqual(matching.smoke_attempts, 5)
        self.assertIsNone(other_quant.smoke_pass_rate)
        self.assertIsNone(download.smoke_pass_rate)

    def test_a_cached_probe_lands_beside_the_smoke_result(self) -> None:
        key = ModelKey("ollama", "llama", "server-gguf")
        probe = _probe_with_all_correct()
        record_probe(self.root, key, probe)
        combo = _combo("llama", backend="ollama", quant="server-gguf")
        attach_measures([combo], load_cache(cache_path(self.root)))
        self.assertEqual(combo.tool_valid_rate, 1.0)
        self.assertEqual(combo.tool_correct_rate, 1.0)
        self.assertIsNone(combo.smoke_pass_rate)


def _probe_with_all_correct() -> ProbeSummary:
    def complete(
        state: object, messages: list, tools: list | None
    ) -> ChatCompletionResult:
        name, args = _PROBE_TOOLS[str(messages[-1]["content"])]
        return ChatCompletionResult(
            text="", tool_calls=[ToolCall(id="c", name=name, arguments=args)]
        )

    with tempfile.TemporaryDirectory() as tmp:
        return run_probe(
            "ollama", "llama", project_root=Path(tmp), complete_turn=complete
        )


class TableTests(unittest.TestCase):
    def test_measured_columns_show_percentages_and_dashes_when_missing(self) -> None:
        rows = [_combo("measured", smoke=0.6, valid=1.0), _combo("unmeasured")]
        text = format_setup_table(rows, _device())
        measured_line = next(
            line
            for line in text.splitlines()
            if "measured" in line and "unmeasured" not in line
        )
        unmeasured_line = next(
            line for line in text.splitlines() if "unmeasured" in line
        )
        self.assertIn(" 60% ", measured_line)
        self.assertIn("100%", measured_line)
        self.assertNotIn("%", unmeasured_line)
        self.assertIn("pass = smoke pass rate", text)


if __name__ == "__main__":
    unittest.main()
