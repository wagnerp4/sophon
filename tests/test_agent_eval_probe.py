from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from backend.openai_compat import ChatCompletionResult, ToolCall
from eval.agent.probe import PROBE_CASES, ProbeSummary, run_probe
from eval.agent.results_cache import (
    ModelKey,
    cache_path,
    find_entry,
    load_cache,
    record_probe,
)

_KEY = ModelKey("lmstudio", "fake-model", "q4")
_ARGS = {
    "Show the folder you are working in.": ("shell_pwd", {}),
    "List the files in the current folder.": ("shell_ls", {}),
    "Read the file notes.txt.": ("shell_read", {"path": "notes.txt"}),
    "Run the shell command: echo probe": ("shell_exec", {"command": "echo probe"}),
    "Change into the folder named src.": ("shell_cd", {"path": "src"}),
}


def _request_of(messages: list) -> str:
    return str(messages[-1]["content"])


def _scripted(reply_for):
    """A fake backend: reply_for(request) gives the completion for one case."""

    def complete(
        state: object, messages: list, tools: list | None
    ) -> ChatCompletionResult:
        return reply_for(_request_of(messages))

    return complete


def _good(request: str) -> ChatCompletionResult:
    name, args = _ARGS[request]
    return ChatCompletionResult(
        text="", tool_calls=[ToolCall(id="c", name=name, arguments=args)]
    )


class ProbeTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _run(self, reply_for) -> ProbeSummary:
        return run_probe(
            "lmstudio",
            "fake-model",
            project_root=self.root,
            complete_turn=_scripted(reply_for),
        )

    def test_every_case_has_a_known_expected_tool_and_a_request(self) -> None:
        self.assertEqual(len(PROBE_CASES), 5)
        self.assertEqual({case.request for case in PROBE_CASES}, set(_ARGS))

    def test_valid_calls_to_the_right_tool_score_full_marks(self) -> None:
        probe = self._run(_good)
        self.assertEqual(probe.parse_valid_rate, 1.0)
        self.assertEqual(probe.correct_tool_rate, 1.0)
        self.assertEqual(probe.infra_errors, 0)

    def test_valid_calls_to_the_wrong_tool_are_parsed_but_not_correct(self) -> None:
        def wrong(request: str) -> ChatCompletionResult:
            return ChatCompletionResult(
                text="", tool_calls=[ToolCall(id="c", name="shell_pwd", arguments={})]
            )

        probe = self._run(wrong)
        # shell_pwd takes no arguments, so its empty call is schema-valid in every case.
        self.assertEqual(probe.parse_valid_rate, 1.0)
        self.assertEqual(probe.correct_tool_rate, 1 / 5)

    def test_arguments_that_are_not_json_are_not_valid(self) -> None:
        def broken(request: str) -> ChatCompletionResult:
            call = ToolCall(
                id="c",
                name=_ARGS[request][0],
                arguments={},
                parse_error="invalid JSON: Expecting value at character 0",
            )
            return ChatCompletionResult(text="", tool_calls=[call])

        probe = self._run(broken)
        self.assertEqual(probe.parse_valid_rate, 0.0)
        self.assertEqual(probe.correct_tool_rate, 1.0)

    def test_arguments_that_miss_a_required_field_are_not_valid(self) -> None:
        def missing_path(request: str) -> ChatCompletionResult:
            if request == "Read the file notes.txt.":
                call = ToolCall(id="c", name="shell_read", arguments={})
                return ChatCompletionResult(text="", tool_calls=[call])
            return _good(request)

        probe = self._run(missing_path)
        bad = [row for row in probe.rows if not row.parse_valid]
        self.assertEqual([row.request for row in bad], ["Read the file notes.txt."])
        self.assertIn("missing required argument", bad[0].error)

    def test_a_tool_name_that_does_not_exist_is_not_valid(self) -> None:
        def invented(request: str) -> ChatCompletionResult:
            call = ToolCall(id="c", name="shell_magic", arguments={})
            return ChatCompletionResult(text="", tool_calls=[call])

        probe = self._run(invented)
        self.assertEqual(probe.parse_valid_rate, 0.0)
        self.assertEqual(probe.correct_tool_rate, 0.0)
        self.assertEqual(probe.rows[0].error, "no such tool")

    def test_a_plain_text_reply_counts_as_no_call(self) -> None:
        probe = self._run(
            lambda request: ChatCompletionResult(text="I would list the files.")
        )
        self.assertEqual(probe.parse_valid_rate, 0.0)
        self.assertEqual(probe.correct_tool_rate, 0.0)
        self.assertEqual(probe.rows[0].error, "no tool call")

    def test_a_backend_failure_is_an_infrastructure_error_not_a_miss(self) -> None:
        def flaky(request: str) -> ChatCompletionResult:
            if request == "Show the folder you are working in.":
                raise ConnectionError("server down")
            return _good(request)

        probe = self._run(flaky)
        self.assertEqual(probe.infra_errors, 1)
        self.assertEqual(probe.answered, 4)
        self.assertEqual(probe.correct_tool_rate, 1.0)
        self.assertIn("server down", probe.rows[0].error)

    def test_a_probe_with_failed_calls_is_not_kept(self) -> None:
        def down(request: str) -> ChatCompletionResult:
            raise ConnectionError("server down")

        line = record_probe(self.root, _KEY, self._run(down))
        self.assertIn("probe not cached", line)
        self.assertFalse(cache_path(self.root).exists())

    def test_a_clean_probe_is_stored_beside_the_model_entry(self) -> None:
        line = record_probe(self.root, _KEY, self._run(_good))
        self.assertIn("cached tool probe", line)
        entry = find_entry(load_cache(cache_path(self.root)), _KEY)
        assert entry is not None
        probe = entry["probe"]
        self.assertEqual(probe["parse_valid_rate"], 1.0)
        self.assertEqual(probe["correct_tool_rate"], 1.0)
        self.assertEqual(probe["cases"], 5)
        self.assertEqual(probe["rows"][0]["expected_tool"], "shell_pwd")

    def test_a_new_probe_replaces_the_old_one(self) -> None:
        record_probe(self.root, _KEY, self._run(_good))
        record_probe(
            self.root, _KEY, self._run(lambda request: ChatCompletionResult(text=""))
        )
        entry = find_entry(load_cache(cache_path(self.root)), _KEY)
        assert entry is not None
        self.assertEqual(entry["probe"]["correct_tool_rate"], 0.0)
        self.assertEqual(len(load_cache(cache_path(self.root))["entries"]), 1)


if __name__ == "__main__":
    unittest.main()
