from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from cli.request_budget import (
    BACKEND_DEFAULT_TIMEOUT_S,
    backend_request_cap,
    budgeted_timeout,
    current_request_timeout_s,
    request_timeout_scope,
)
from eval.agent.metrics import AttemptTimeout, UsageMeter

_TIMEOUT_VARS = (
    "SOPHON_LM_STUDIO_TIMEOUT_S",
    "OLLAMA_CHAT_TIMEOUT_S",
    "SOPHON_OPENAI_TIMEOUT_S",
    "SOPHON_ANTHROPIC_TIMEOUT_S",
    "SOPHON_GEMINI_TIMEOUT_S",
)


def _clean_env() -> dict[str, str]:
    return {key: value for key, value in os.environ.items() if key not in _TIMEOUT_VARS}


class RequestCapTests(unittest.TestCase):
    def test_default_cap_is_the_backend_default_when_no_override(self) -> None:
        with mock.patch.dict(os.environ, _clean_env(), clear=True):
            self.assertEqual(backend_request_cap("lmstudio"), BACKEND_DEFAULT_TIMEOUT_S)
            self.assertEqual(backend_request_cap("ollama"), BACKEND_DEFAULT_TIMEOUT_S)

    def test_env_override_sets_the_cap_per_backend(self) -> None:
        env = {
            **_clean_env(),
            "SOPHON_LM_STUDIO_TIMEOUT_S": "900",
            "OLLAMA_CHAT_TIMEOUT_S": "120",
        }
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(backend_request_cap("lmstudio"), 900.0)
            self.assertEqual(backend_request_cap("ollama"), 120.0)

    def test_configured_cap_replaces_the_default_and_env_still_bounds_it(self) -> None:
        with mock.patch.dict(os.environ, _clean_env(), clear=True):
            self.assertEqual(backend_request_cap("lmstudio", 3600.0), 3600.0)
        env = {**_clean_env(), "SOPHON_LM_STUDIO_TIMEOUT_S": "100"}
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(backend_request_cap("lmstudio", 3600.0), 100.0)
            self.assertEqual(backend_request_cap("lmstudio", 40.0), 40.0)

    def test_backend_without_a_request_timeout_has_no_cap(self) -> None:
        self.assertIsNone(backend_request_cap("hf"))
        self.assertIsNone(budgeted_timeout("hf", 300.0))


class BudgetedTimeoutTests(unittest.TestCase):
    def test_usable_budget_shorter_than_the_cap_wins(self) -> None:
        with mock.patch.dict(os.environ, _clean_env(), clear=True):
            self.assertEqual(budgeted_timeout("lmstudio", 594.0), 594.0)

    def test_cap_shorter_than_the_usable_budget_wins(self) -> None:
        with mock.patch.dict(os.environ, _clean_env(), clear=True):
            self.assertEqual(
                budgeted_timeout("lmstudio", 3000.0), BACKEND_DEFAULT_TIMEOUT_S
            )

    def test_env_override_still_caps_a_large_budget(self) -> None:
        env = {**_clean_env(), "SOPHON_LM_STUDIO_TIMEOUT_S": "100"}
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(budgeted_timeout("lmstudio", 3000.0), 100.0)


class RequestTimeoutScopeTests(unittest.TestCase):
    def test_scope_sets_and_restores_the_timeout(self) -> None:
        self.assertIsNone(current_request_timeout_s())
        with request_timeout_scope(42.0):
            self.assertEqual(current_request_timeout_s(), 42.0)
            with request_timeout_scope(None):
                self.assertIsNone(current_request_timeout_s())
            self.assertEqual(current_request_timeout_s(), 42.0)
        self.assertIsNone(current_request_timeout_s())

    def test_scope_restores_after_an_exception(self) -> None:
        with self.assertRaises(RuntimeError), request_timeout_scope(7.0):
            raise RuntimeError("boom")
        self.assertIsNone(current_request_timeout_s())


class ServerChatCompleteTests(unittest.TestCase):
    def test_timeout_reaches_the_server_adapter(self) -> None:
        from backend import chat_resolve

        adapter = mock.Mock()
        adapter.chat_complete.return_value = "ok"
        with mock.patch.object(
            chat_resolve, "_load_server_adapter", return_value=adapter
        ):
            chat_resolve.server_chat_complete(
                "lmstudio",
                model="m",
                messages=[],
                max_new_tokens=8,
                timeout_s=55.0,
            )
        self.assertEqual(adapter.chat_complete.call_args.kwargs["timeout_s"], 55.0)

    def test_timeout_reaches_the_ollama_chat_call(self) -> None:
        from backend import chat_resolve

        with mock.patch("backend.ollama.backend.chat_complete_result") as chat:
            chat_resolve.server_chat_complete(
                "ollama",
                model="m",
                messages=[],
                max_new_tokens=8,
                timeout_s=55.0,
            )
        self.assertEqual(chat.call_args.kwargs["timeout_s"], 55.0)

    def test_no_timeout_leaves_the_backend_default(self) -> None:
        from backend import chat_resolve

        adapter = mock.Mock()
        with mock.patch.object(
            chat_resolve, "_load_server_adapter", return_value=adapter
        ):
            chat_resolve.server_chat_complete(
                "lmstudio", model="m", messages=[], max_new_tokens=8
            )
        self.assertIsNone(adapter.chat_complete.call_args.kwargs["timeout_s"])


class CompleteChatTurnTests(unittest.TestCase):
    def test_scoped_timeout_is_passed_to_the_server_call(self) -> None:
        from backend import chat_resolve
        from cli.agent_runtime import complete_chat_turn

        state = SimpleNamespace(
            backend_id="lmstudio",
            server_model="m",
            params=SimpleNamespace(max_new_tokens=8, temperature=0.0, top_p=1.0),
        )
        seen: list[object] = []

        def server_call(backend_id: str, **kwargs: object) -> object:
            seen.append(kwargs.get("timeout_s"))
            return SimpleNamespace(text="ok", tool_calls=None, finish_reason="stop")

        with (
            mock.patch.object(
                chat_resolve, "server_chat_complete", side_effect=server_call
            ),
            mock.patch("backend.energy.gate.guard_completion", return_value=None),
            mock.patch("backend.energy.gate.record_completion"),
        ):
            with request_timeout_scope(123.0):
                complete_chat_turn(state, [{"role": "user", "content": "hi"}], None)
            complete_chat_turn(state, [{"role": "user", "content": "hi"}], None)
        self.assertEqual(seen, [123.0, None])


class FakeClock:
    def __init__(self, now: float = 0.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


class RecordingEvents:
    def __init__(self) -> None:
        self.budget_rows: list[dict[str, object]] = []

    def budget(self, **fields: object) -> None:
        self.budget_rows.append(fields)


def _answer() -> SimpleNamespace:
    return SimpleNamespace(
        prompt_tokens=1, completion_tokens=1, text="ok", tool_calls=None
    )


class UsageMeterBudgetTests(unittest.TestCase):
    """The meter sets each call's timeout from the run's remaining budget, with a fake clock."""

    def _meter(self, complete, clock: FakeClock, deadline: float | None, **kwargs):
        return UsageMeter(complete, deadline=deadline, clock=clock, **kwargs)

    def test_request_timeout_shrinks_as_the_budget_runs_down(self) -> None:
        seen: list[float | None] = []
        clock = FakeClock(0.0)

        def complete(state, messages, tools):
            seen.append(current_request_timeout_s())
            return _answer()

        meter = self._meter(complete, clock, deadline=900.0)
        state = SimpleNamespace(backend_id="lmstudio")
        with mock.patch.dict(os.environ, {"SOPHON_LM_STUDIO_TIMEOUT_S": "2000"}):
            meter(state, [], None)  # usable 870 s
            clock.now = 500.0
            meter(state, [], None)  # usable 370 s
        self.assertEqual(seen, [870.0, 370.0])

    def test_call_is_refused_below_the_minimum_and_nothing_is_sent(self) -> None:
        calls: list[int] = []
        events = RecordingEvents()
        clock = FakeClock(850.0)  # 50 s left, 30 s kept back: 20 s usable, under 60 s

        def complete(state, messages, tools):
            calls.append(1)
            return _answer()

        meter = self._meter(complete, clock, deadline=900.0)
        state = SimpleNamespace(backend_id="lmstudio", events=events)
        with self.assertRaises(AttemptTimeout) as raised:
            meter(state, [], None)
        self.assertIn("minimum", str(raised.exception))
        self.assertEqual(calls, [])
        self.assertEqual(meter.model_calls, 0)
        self.assertEqual(events.budget_rows[0]["kind"], "stop")
        self.assertEqual(events.budget_rows[0]["model_calls"], 0)

    def test_usable_time_exactly_at_the_minimum_is_allowed(self) -> None:
        seen: list[float | None] = []
        clock = FakeClock(0.0)

        def complete(state, messages, tools):
            seen.append(current_request_timeout_s())
            return _answer()

        meter = self._meter(
            complete, clock, deadline=90.0
        )  # 90 - 30 margin = 60 usable
        with mock.patch.dict(os.environ, {"SOPHON_LM_STUDIO_TIMEOUT_S": "2000"}):
            meter(SimpleNamespace(backend_id="lmstudio"), [], None)
        self.assertEqual(seen, [60.0])

    def test_env_override_still_caps_the_request_timeout(self) -> None:
        seen: list[float | None] = []
        clock = FakeClock(0.0)

        def complete(state, messages, tools):
            seen.append(current_request_timeout_s())
            return _answer()

        meter = self._meter(complete, clock, deadline=3000.0)
        with mock.patch.dict(os.environ, {"SOPHON_LM_STUDIO_TIMEOUT_S": "100"}):
            meter(SimpleNamespace(backend_id="lmstudio"), [], None)
        self.assertEqual(seen, [100.0])

    def test_no_deadline_means_no_request_timeout_and_no_refusal(self) -> None:
        seen: list[float | None] = []

        def complete(state, messages, tools):
            seen.append(current_request_timeout_s())
            return _answer()

        meter = self._meter(complete, FakeClock(1e9), deadline=None)
        meter(SimpleNamespace(backend_id="lmstudio"), [], None)
        self.assertEqual(seen, [None])

    def test_in_process_backend_is_refused_below_the_minimum_too(self) -> None:
        clock = FakeClock(850.0)
        calls: list[int] = []

        def complete(state, messages, tools):
            calls.append(1)
            return _answer()

        meter = self._meter(complete, clock, deadline=900.0)
        with self.assertRaises(AttemptTimeout):
            meter(SimpleNamespace(backend_id="hf"), [], None)
        self.assertEqual(calls, [])

    def test_call_cut_at_the_budget_is_a_timeout_not_a_backend_error(self) -> None:
        clock = FakeClock(0.0)
        events = RecordingEvents()

        def complete(state, messages, tools):
            clock.now = 870.0  # the request ran to the budget's own limit (900 - 30)
            raise TimeoutError("timed out")

        meter = self._meter(complete, clock, deadline=900.0)
        state = SimpleNamespace(backend_id="lmstudio", events=events)
        env = {"SOPHON_LM_STUDIO_TIMEOUT_S": "2000"}
        with mock.patch.dict(os.environ, env), self.assertRaises(AttemptTimeout):
            meter(state, [], None)
        self.assertFalse(meter.backend_failed)
        self.assertEqual(meter.model_calls, 1)
        self.assertEqual(events.budget_rows[0]["kind"], "cut")
        self.assertEqual(events.budget_rows[0]["timeout_s"], 870.0)

    def test_timeout_at_the_backend_cap_is_still_a_backend_error(self) -> None:
        clock = FakeClock(0.0)

        def complete(state, messages, tools):
            clock.now = 100.0  # the env cap ended it, well before the budget
            raise TimeoutError("timed out")

        meter = self._meter(complete, clock, deadline=900.0)
        env = {"SOPHON_LM_STUDIO_TIMEOUT_S": "100"}
        with mock.patch.dict(os.environ, env), self.assertRaises(TimeoutError):
            meter(SimpleNamespace(backend_id="lmstudio"), [], None)
        self.assertTrue(meter.backend_failed)

    def test_other_error_at_the_budget_is_still_a_backend_error(self) -> None:
        clock = FakeClock(0.0)

        def complete(state, messages, tools):
            clock.now = 870.0
            raise ConnectionError("server down")

        meter = self._meter(complete, clock, deadline=900.0)
        env = {"SOPHON_LM_STUDIO_TIMEOUT_S": "2000"}
        with mock.patch.dict(os.environ, env), self.assertRaises(ConnectionError):
            meter(SimpleNamespace(backend_id="lmstudio"), [], None)
        self.assertTrue(meter.backend_failed)


if __name__ == "__main__":
    unittest.main()
