"""root_create defaults to allow for chat, headless run and the eval, and falls back to strict where
the route cannot keep it. An explicit allow on such a route stays an error.

The live tests run real commands through the shell path; they skip where bubblewrap or Landlock
is missing. The rest needs neither.
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

_ROOT = Path(__file__).resolve().parents[1]
_SRC = _ROOT / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from eval.agent.attempt import AttemptSpec
from eval.agent.cli import build_parser
from eval.agent.tools import build_harness, build_session
from harness.sandbox_profile import (
    BUILTINS,
    combine,
    parse_profile,
    root_create_request,
)
from integrations.shell import sandbox
from integrations.shell.refusal import REFUSAL_LIMIT, RefusalGuard, classify
from integrations.shell.runner import ShellSession
from integrations.shell.tools import SHELL_EXEC, execute_shell_tool

ROOT_CREATE_HINT = "does not allow creating new entries in the project root"
NOTICE = "runs strict"


def _workspace() -> Path:
    ws = Path(tempfile.mkdtemp(prefix="sophon-root-default-")) / "ws"
    ws.mkdir()
    (ws / ".sophon").mkdir()
    return ws


def _session(
    ws: Path, *, backend: str = "auto", root_create: bool = True, explicit: bool = False
) -> ShellSession:
    session = ShellSession(cwd=ws)
    session.sandbox_mode = "workspace-write"
    session.sandbox_backend = backend
    session.sandbox_workspace = ws
    session.sandbox_root_create = root_create
    session.sandbox_root_create_explicit = explicit
    return session


def _landlock_alone():
    """Pins the route to Landlock alone: no bubblewrap, no WSL interop."""
    return (
        patch.object(sandbox, "trusted_bwrap", return_value=None),
        patch.object(sandbox, "wsl_interop_enabled", return_value=False),
        patch.object(sandbox, "landlock_usable", return_value=True),
    )


def _layered():
    """Pins the route to bubblewrap with Landlock, the one where allow applies."""
    return (
        patch.object(sandbox, "landlock_usable", return_value=True),
        patch.object(sandbox, "wsl_interop_enabled", return_value=False),
    )


class _Patched:
    def __init__(self, patches) -> None:
        self._patches = list(patches)

    def __enter__(self) -> None:
        for item in self._patches:
            item.start()

    def __exit__(self, *exc: object) -> None:
        for item in self._patches:
            item.stop()


class DefaultsTests(unittest.TestCase):
    def test_chat_profiles_default_to_allow(self) -> None:
        # chat and sophon-cli run take their session setting from the profile they are given.
        self.assertEqual(
            root_create_request(BUILTINS["workspace-write"]), (True, False)
        )
        self.assertEqual(
            root_create_request(parse_profile("writer", {"workspace": "rw"})),
            (True, False),
        )

    def test_a_profile_that_names_strict_is_strict_and_explicit(self) -> None:
        strict = parse_profile("writer", {"workspace": "rw", "root_create": "strict"})
        self.assertEqual(root_create_request(strict), (False, True))

    def test_no_profile_means_strict(self) -> None:
        self.assertEqual(root_create_request(None), (False, False))

    def test_eval_spec_defaults_to_allow_and_is_not_explicit(self) -> None:
        spec = AttemptSpec(backend_id="lmstudio", model="m")
        self.assertEqual(
            (spec.root_create, spec.root_create_explicit), ("allow", False)
        )

    def test_eval_cli_defaults_to_allow_and_only_a_typed_value_is_explicit(
        self,
    ) -> None:
        args = build_parser().parse_args(["--backend", "lmstudio", "--model", "m"])
        self.assertIsNone(
            args.root_create
        )  # the caller maps None to allow, not explicit
        typed = build_parser().parse_args(
            ["--backend", "lmstudio", "--model", "m", "--root-create", "strict"]
        )
        self.assertEqual(typed.root_create, "strict")

    def test_eval_session_takes_the_profile_default_and_a_typed_strict(self) -> None:
        workdir = Path(tempfile.mkdtemp(prefix="sophon-root-default-eval-"))
        harness = build_harness(workdir, "workspace-write")
        default = build_session(harness, workdir, 10.0, root_create=True)
        self.assertEqual(
            (default.sandbox_root_create, default.sandbox_root_create_explicit),
            (True, False),
        )
        typed = build_session(
            harness, workdir, 10.0, root_create=False, root_create_explicit=True
        )
        self.assertEqual(
            (typed.sandbox_root_create, typed.sandbox_root_create_explicit),
            (False, True),
        )


class ChildNarrowingTests(unittest.TestCase):
    def test_a_child_profile_can_narrow_the_default_allow_to_strict(self) -> None:
        parent = parse_profile("parent", {"backend": "bwrap", "workspace": "rw"})
        child = parse_profile(
            "child", {"backend": "bwrap", "workspace": "rw", "root_create": "strict"}
        )
        self.assertEqual(combine(parent, child).root_create, "strict")
        self.assertEqual(root_create_request(combine(parent, child)), (False, True))

    def test_two_default_profiles_stay_allow(self) -> None:
        parent = parse_profile("parent", {"backend": "bwrap", "workspace": "rw"})
        child = parse_profile("child", {"backend": "bwrap", "workspace": "rw"})
        self.assertEqual(combine(parent, child).root_create, "allow")


class LandlockAloneFallbackTests(unittest.TestCase):
    def setUp(self) -> None:
        if not sandbox.landlock_supported():
            self.skipTest("Landlock ABI 4 is not available here")

    def test_default_allow_falls_back_to_strict_with_one_notice(self) -> None:
        ws = _workspace()
        session = _session(ws, explicit=False)
        with _Patched(_landlock_alone()):
            first = execute_shell_tool(
                session, SHELL_EXEC, {"command": "echo 3 > answer.txt; echo done"}
            )
            second = execute_shell_tool(
                session, SHELL_EXEC, {"command": "echo 3 > other.txt; echo done"}
            )
        self.assertFalse((ws / "answer.txt").exists())  # the fallback is strict
        self.assertIn(NOTICE, first)
        self.assertIn(
            ROOT_CREATE_HINT, first
        )  # the strict hint applies: strict is in effect
        self.assertNotIn(NOTICE, second)  # one notice per session
        self.assertFalse(session.root_create_in_effect)

    def test_an_explicit_allow_still_errors_on_landlock_alone(self) -> None:
        ws = _workspace()
        session = _session(ws, explicit=True)
        with _Patched(_landlock_alone()):
            body = execute_shell_tool(
                session, SHELL_EXEC, {"command": "echo 3 > answer.txt"}
            )
        self.assertIn("root_create allow needs bubblewrap", body)
        self.assertNotIn(NOTICE, body)
        self.assertFalse((ws / "answer.txt").exists())

    def test_strict_on_landlock_alone_gives_no_notice(self) -> None:
        ws = _workspace()
        session = _session(ws, root_create=False, explicit=False)
        with _Patched(_landlock_alone()):
            body = execute_shell_tool(session, SHELL_EXEC, {"command": "echo ok"})
        self.assertNotIn(NOTICE, body)


class LayeredRouteTests(unittest.TestCase):
    def setUp(self) -> None:
        if sandbox.trusted_bwrap() is None or not sandbox.landlock_supported():
            self.skipTest(
                "bubblewrap and Landlock ABI 4 are needed for the layered route"
            )

    def test_default_allow_creates_the_root_entry_and_drops_the_strict_hint(
        self,
    ) -> None:
        ws = _workspace()
        session = _session(ws, explicit=False)
        with _Patched(_layered()):
            body = execute_shell_tool(
                session, SHELL_EXEC, {"command": "echo 3 > answer.txt; cat answer.txt"}
            )
        self.assertEqual((ws / "answer.txt").read_text(encoding="utf-8"), "3\n")
        self.assertNotIn(NOTICE, body)
        self.assertNotIn(ROOT_CREATE_HINT, body)
        self.assertTrue(session.root_create_in_effect)

    def test_the_refusal_guard_does_not_stop_root_writes_while_allow_is_in_effect(
        self,
    ) -> None:
        ws = _workspace()
        session = _session(ws, explicit=False)
        session.root_create_in_effect = True
        guard = RefusalGuard()
        command = "echo 3 > new.txt"
        from integrations.shell.refusal import Refusal

        refusal = Refusal(rule="root-create", target="new.txt", hint="x")
        for _ in range(REFUSAL_LIMIT):
            guard.record(refusal)
        self.assertIsNone(guard.blocked(command, session))
        session.root_create_in_effect = False
        self.assertIsNotNone(guard.blocked(command, session))


class RefusalHintTests(unittest.TestCase):
    def test_the_root_create_hint_is_for_strict_only(self) -> None:
        ws = _workspace()
        output = "bash: line 1: new.txt: Permission denied"
        strict = classify(
            output,
            mode="workspace-write",
            workspace=ws,
            cwd=ws,
            command="echo 3 > new.txt",
        )
        self.assertIsNotNone(strict)
        self.assertEqual(strict.rule, "root-create")
        allowed = classify(
            output,
            mode="workspace-write",
            workspace=ws,
            cwd=ws,
            command="echo 3 > new.txt",
            root_create=True,
        )
        self.assertFalse(allowed is not None and allowed.rule == "root-create")


class RouteTests(unittest.TestCase):
    def test_bubblewrap_alone_and_other_platforms_are_off(self) -> None:
        ws = _workspace()
        with (
            patch.object(sandbox, "trusted_bwrap", return_value="/usr/bin/bwrap"),
            patch.object(sandbox, "landlock_usable", return_value=False),
            patch.object(sandbox, "wsl_interop_enabled", return_value=False),
        ):
            route = sandbox.root_create_route(
                workspace=ws, backend="auto", requested=True, explicit=False
            )
        self.assertEqual(route, "off")
        with patch.object(sandbox.sys, "platform", "darwin"):
            self.assertEqual(
                sandbox.root_create_route(
                    workspace=ws, backend="auto", requested=True, explicit=False
                ),
                "off",
            )


if __name__ == "__main__":
    unittest.main()
