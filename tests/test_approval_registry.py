from __future__ import annotations

import os
import sys
import threading
import unittest
from pathlib import Path
from unittest import mock

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from cli.approval_registry import (
    DECISION_TIMEOUT,
    SOURCE_TIMEOUT,
    SOURCE_UI,
    TIMEOUT_ENV,
    ApprovalRegistry,
    approval_timeout_from_env,
)
from harness.approval import (
    DECISION_DENY,
    DECISION_ONCE,
    DECISION_PERSIST,
    RISK_HIGH,
    RISK_UNDOABLE,
    PermissionRequest,
)
from harness.risk import assess_risk


def _request(
    risk: str = RISK_HIGH, rules: list[str] | None = None
) -> PermissionRequest:
    return PermissionRequest(
        tool="shell_exec",
        summary="ls",
        persist_rules=["shell_exec(ls)"] if rules is None else rules,
        risk=risk,
    )


class _Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


class RegistryAnswerTest(unittest.TestCase):
    def test_an_answer_by_id_resolves_that_request_once(self) -> None:
        registry = ApprovalRegistry()
        pending = registry.open(_request())
        self.assertTrue(registry.answer(pending.request_id, DECISION_ONCE))
        self.assertEqual(registry.wait(pending), (DECISION_ONCE, SOURCE_UI))

    def test_a_second_answer_to_the_same_id_is_refused(self) -> None:
        registry = ApprovalRegistry()
        pending = registry.open(_request())
        self.assertTrue(registry.answer(pending.request_id, DECISION_DENY))
        self.assertFalse(registry.answer(pending.request_id, DECISION_ONCE))
        self.assertEqual(registry.wait(pending), (DECISION_DENY, SOURCE_UI))

    def test_an_unknown_id_is_refused(self) -> None:
        registry = ApprovalRegistry()
        registry.open(_request())
        self.assertFalse(registry.answer("apr_000000000000", DECISION_ONCE))

    def test_a_decision_outside_the_three_choices_is_refused(self) -> None:
        registry = ApprovalRegistry()
        pending = registry.open(_request())
        self.assertFalse(registry.answer(pending.request_id, "allow-everything"))
        self.assertEqual(registry.pending_ids(), [pending.request_id])

    def test_two_pending_requests_are_answered_out_of_order_by_id(self) -> None:
        registry = ApprovalRegistry()
        first = registry.open(_request())
        second = registry.open(_request())
        self.assertNotEqual(first.request_id, second.request_id)
        self.assertTrue(registry.answer(second.request_id, DECISION_DENY))
        self.assertTrue(registry.answer(first.request_id, DECISION_ONCE))
        self.assertEqual(registry.wait(first), (DECISION_ONCE, SOURCE_UI))
        self.assertEqual(registry.wait(second), (DECISION_DENY, SOURCE_UI))
        self.assertEqual(registry.pending_ids(), [])

    def test_persist_is_refused_when_the_risk_is_the_higher_level(self) -> None:
        registry = ApprovalRegistry()
        pending = registry.open(_request(risk=RISK_HIGH))
        self.assertFalse(pending.persist_offered)
        self.assertFalse(registry.answer(pending.request_id, DECISION_PERSIST))
        self.assertTrue(registry.answer(pending.request_id, DECISION_ONCE))

    def test_persist_is_allowed_for_the_lower_risk_level_with_a_rule(self) -> None:
        registry = ApprovalRegistry()
        pending = registry.open(_request(risk=RISK_UNDOABLE))
        self.assertTrue(registry.answer(pending.request_id, DECISION_PERSIST))
        self.assertEqual(registry.wait(pending), (DECISION_PERSIST, SOURCE_UI))

    def test_a_request_too_long_to_show_can_only_be_denied_by_id(self) -> None:
        registry = ApprovalRegistry()
        request = PermissionRequest(
            tool="shell_exec",
            summary="echo " + "a" * 20_000 + "; rm -rf x",
            persist_rules=["shell_exec(x)"],
            risk=RISK_UNDOABLE,
        )
        pending = registry.open(request)
        self.assertFalse(registry.answer(pending.request_id, DECISION_ONCE))
        self.assertFalse(registry.answer(pending.request_id, DECISION_PERSIST))
        self.assertEqual(registry.pending_ids(), [pending.request_id])
        self.assertTrue(registry.answer(pending.request_id, DECISION_DENY))

    def test_a_blocking_prompt_answer_is_not_subject_to_the_persist_rule(self) -> None:
        registry = ApprovalRegistry()
        pending = registry.open(_request(risk=RISK_HIGH))
        registry.resolve_local(pending, DECISION_PERSIST)
        self.assertEqual(registry.wait(pending), (DECISION_PERSIST, SOURCE_UI))

    def test_a_blocking_prompt_answer_outside_the_choices_is_a_deny(self) -> None:
        registry = ApprovalRegistry()
        pending = registry.open(_request())
        registry.resolve_local(pending, "")
        self.assertEqual(registry.wait(pending), (DECISION_DENY, SOURCE_UI))

    def test_an_answer_from_another_thread_wakes_the_wait(self) -> None:
        registry = ApprovalRegistry()
        pending = registry.open(_request())
        timer = threading.Timer(
            0.05, registry.answer, args=(pending.request_id, DECISION_ONCE)
        )
        timer.start()
        try:
            self.assertEqual(registry.wait(pending), (DECISION_ONCE, SOURCE_UI))
        finally:
            timer.cancel()


class RegistryTimeoutTest(unittest.TestCase):
    def test_no_answer_in_time_denies(self) -> None:
        registry = ApprovalRegistry(timeout_s=0.01)
        pending = registry.open(_request())
        self.assertEqual(registry.wait(pending), (DECISION_TIMEOUT, SOURCE_TIMEOUT))
        self.assertEqual(registry.pending_ids(), [])

    def test_a_late_answer_after_the_timeout_is_refused(self) -> None:
        registry = ApprovalRegistry(timeout_s=0.01)
        pending = registry.open(_request())
        registry.wait(pending)
        self.assertFalse(registry.answer(pending.request_id, DECISION_ONCE))

    def test_no_timeout_waits_for_the_answer_that_arrives(self) -> None:
        registry = ApprovalRegistry(timeout_s=None)
        pending = registry.open(_request())
        registry.answer(pending.request_id, DECISION_ONCE)
        self.assertEqual(registry.wait(pending), (DECISION_ONCE, SOURCE_UI))

    def test_a_request_takes_the_registry_timeout(self) -> None:
        registry = ApprovalRegistry(timeout_s=30.0)
        pending = registry.open(_request())
        self.assertEqual(pending.timeout_s, 30.0)

    def test_the_clock_is_read_when_a_request_opens(self) -> None:
        clock = _Clock()
        registry = ApprovalRegistry(clock=clock)
        self.assertEqual(registry.open(_request()).opened_at, 100.0)


class TimeoutFromEnvTest(unittest.TestCase):
    def test_unset_means_no_timeout(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop(TIMEOUT_ENV, None)
            self.assertIsNone(approval_timeout_from_env())

    def test_a_positive_number_is_the_timeout(self) -> None:
        with mock.patch.dict(os.environ, {TIMEOUT_ENV: "2.5"}):
            self.assertEqual(approval_timeout_from_env(), 2.5)

    def test_an_invalid_or_zero_value_means_no_timeout_and_says_so(self) -> None:
        for raw in ("soon", "0", "-3"):
            with self.subTest(raw=raw), mock.patch.dict(os.environ, {TIMEOUT_ENV: raw}):
                with mock.patch("sys.stderr") as err:
                    self.assertIsNone(approval_timeout_from_env())
                self.assertTrue(err.write.called)


class RiskTest(unittest.TestCase):
    def setUp(self) -> None:
        self.workspace = Path(self._tmp()).resolve()

    def _tmp(self) -> str:
        import tempfile

        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        return directory.name

    def test_an_edit_inside_the_workspace_is_undoable_and_offers_persist(self) -> None:
        target = self.workspace / "notes.md"
        assessed = assess_risk(
            "editor_propose_edit", target=target, workspace=self.workspace
        )
        self.assertEqual(assessed.risk, RISK_UNDOABLE)
        self.assertTrue(assessed.in_project)
        self.assertIn("Review", assessed.undo)
        self.assertFalse(assessed.network)

    def test_an_edit_outside_the_workspace_is_the_higher_level(self) -> None:
        outside = self.workspace.parent / "elsewhere.md"
        assessed = assess_risk(
            "editor_propose_edit", target=outside, workspace=self.workspace
        )
        self.assertEqual(assessed.risk, RISK_HIGH)
        self.assertFalse(assessed.in_project)
        self.assertEqual(assessed.undo, "")

    def test_an_unknown_target_is_the_higher_level_with_unknown_scope(self) -> None:
        assessed = assess_risk(
            "editor_propose_edit", target=None, workspace=self.workspace
        )
        self.assertEqual(assessed.risk, RISK_HIGH)
        self.assertIsNone(assessed.in_project)

    def test_shell_and_unknown_tools_are_the_higher_level(self) -> None:
        target = self.workspace / "x"
        for tool in ("shell_exec", "github_create", "vm_type", "some_new_tool"):
            with self.subTest(tool=tool):
                assessed = assess_risk(tool, target=target, workspace=self.workspace)
                self.assertEqual(assessed.risk, RISK_HIGH)
                self.assertIsNone(assessed.network)

    def test_a_permission_request_with_the_higher_level_is_the_default(self) -> None:
        request = PermissionRequest(tool="x", summary="", persist_rules=["x"])
        self.assertEqual(request.risk, RISK_HIGH)
        self.assertFalse(request.persist_offered)


if __name__ == "__main__":
    unittest.main()
