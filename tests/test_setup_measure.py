from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

import yaml

from backend.openai_compat import ChatCompletionResult, ToolCall
from cli.setup_measure import measure_targets, run_measure
from cli.setup_recommend import SetupCombo, attach_measures
from eval.agent.probe import PROBE_SYSTEM_PROMPT
from eval.agent.results_cache import cache_path, load_cache

_PROBE_TOOLS = {
    "Show the folder you are working in.": ("shell_pwd", {}),
    "List the files in the current folder.": ("shell_ls", {}),
    "Read the file notes.txt.": ("shell_read", {"path": "notes.txt"}),
    "Run the shell command: echo probe": ("shell_exec", {"command": "echo probe"}),
    "Change into the folder named src.": ("shell_cd", {"path": "src"}),
}
_CHECKER = (
    "import sys\n"
    "from pathlib import Path\n"
    "sys.exit(0 if Path('a.txt').read_text(encoding='utf-8') == 'two\\n' else 1)\n"
)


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


class TargetTests(unittest.TestCase):
    def test_targets_are_the_first_unmeasured_local_models_in_rank_order(self) -> None:
        ranked = [
            _combo("done", smoke=0.9),
            _combo("download", backend="hf"),
            _combo("one"),
            _combo("one", quant="q8"),
            _combo("two", backend="ollama"),
            _combo("three"),
            _combo("four"),
        ]
        picked = measure_targets(ranked, limit=3)
        self.assertEqual([row.model_id for row in picked], ["one", "one", "two"])
        self.assertEqual([row.quant for row in picked], ["q4", "q8", "q4"])

    def test_nothing_to_measure_when_every_local_model_has_a_result(self) -> None:
        self.assertEqual(measure_targets([_combo("done", smoke=0.5)]), [])


class RunMeasureTests(unittest.TestCase):
    """The whole path with a fake backend: probe, smoke suite, cache, and the terminal lines."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.tasks_dir = self.root / "tasks"
        self.tasks_dir.mkdir()
        data = {
            "id": "write-two",
            "kind": "file-edit",
            "description": "write two",
            "instruction": "Make a.txt say two.",
            "smoke": True,
            "budget": {"max_rounds": 3, "timeout_s": 120},
            "fixture": {"a.txt": "one\n"},
            "checker": _CHECKER,
            "reference": {"a.txt": "two\n"},
        }
        (self.tasks_dir / "write-two.yaml").write_text(
            yaml.safe_dump(data), encoding="utf-8"
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_probe_and_smoke_are_cached_for_the_candidate(self) -> None:
        lines: list[str] = []
        target = _combo("fake-model", backend="lmstudio", quant="q4")
        run_measure(
            self.root,
            [target],
            emit=lines.append,
            complete_turn=_fake_backend,
            tasks_dir=self.tasks_dir,
            out_root=self.root / "out",
            sandbox="full",
        )
        data = load_cache(cache_path(self.root))
        self.assertEqual(len(data["entries"]), 1)
        entry = data["entries"][0]
        self.assertEqual(
            (entry["backend"], entry["model"], entry["quant"]),
            ("lmstudio", "fake-model", "q4"),
        )
        self.assertEqual(entry["probe"]["correct_tool_rate"], 1.0)
        self.assertEqual(entry["suites"]["smoke"]["pass_rate"], 1.0)
        self.assertTrue(any("cached tool probe" in line for line in lines))
        self.assertTrue(any("smoke: pass 100%" in line for line in lines))
        self.assertTrue(any("cached smoke" in line for line in lines))

    def test_the_new_result_is_what_the_next_ranking_sees(self) -> None:
        target = _combo("fake-model", backend="lmstudio", quant="q4")
        run_measure(
            self.root,
            [target],
            emit=lambda line: None,
            complete_turn=_fake_backend,
            tasks_dir=self.tasks_dir,
            out_root=self.root / "out",
            sandbox="full",
        )
        fresh = _combo("fake-model", backend="lmstudio", quant="q4")
        attach_measures([fresh], load_cache(cache_path(self.root)))
        self.assertEqual(fresh.smoke_pass_rate, 1.0)
        self.assertEqual(fresh.tool_correct_rate, 1.0)

    def test_a_missing_task_folder_is_reported_and_nothing_is_cached(self) -> None:
        lines: list[str] = []
        run_measure(
            self.root,
            [_combo("fake-model")],
            emit=lines.append,
            complete_turn=_fake_backend,
            tasks_dir=self.root / "no-such-folder",
            out_root=self.root / "out",
            sandbox="full",
        )
        self.assertTrue(any(line.startswith("(setup measure:") for line in lines))
        self.assertFalse(cache_path(self.root).exists())


def _fake_backend(
    state: object, messages: list, tools: list | None
) -> ChatCompletionResult:
    """Answers the probe with the right tool; writes the smoke fix on the first call of a task."""
    if messages[0]["content"] == PROBE_SYSTEM_PROMPT:
        name, args = _PROBE_TOOLS[str(messages[-1]["content"])]
        return ChatCompletionResult(
            text="", tool_calls=[ToolCall(id="p", name=name, arguments=args)]
        )
    if any(message.get("role") == "tool" for message in messages):
        return ChatCompletionResult(text="done")
    call = ToolCall(
        id="k", name="shell_exec", arguments={"command": "echo two > a.txt"}
    )
    return ChatCompletionResult(text="", tool_calls=[call])


if __name__ == "__main__":
    unittest.main()
