from __future__ import annotations

import shutil
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from hooks.config import HookSpec
from hooks.engine import HookEngine


def _spec(
    argv: list[str], *, event: str = "PreToolUse", on_failure: str = "allow"
) -> HookSpec:
    return HookSpec(
        event=event,
        argv=tuple(argv),
        matcher=None,
        timeout_s=20.0,
        on_failure=on_failure,
        source="user",
        origin="test",
    )


class EngineTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="sophon-hook-engine-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.calls = self.tmp / "calls.txt"

    def _logger_hook(self, name: str, body: str) -> list[str]:
        path = self.tmp / name
        path.write_text(textwrap.dedent(body), encoding="utf-8")
        return [sys.executable, str(path)]

    def _engine(self, *specs: HookSpec, logged: list | None = None) -> HookEngine:
        def on_run(result, context):
            if logged is not None:
                logged.append((result.spec.origin, context["tool"], result.decision))

        return HookEngine(specs, session_id="s1", cwd=self.tmp, on_run=on_run)

    def test_first_block_stops_later_hooks(self) -> None:
        recorder = self._logger_hook(
            "record.py",
            f"import sys, pathlib\npathlib.Path({str(self.calls)!r}).open('a').write(sys.argv[1] + chr(10))\n",
        )
        block = self._logger_hook(
            "block.py", "import sys\nsys.stderr.write('nope')\nsys.exit(2)\n"
        )
        first = _spec(recorder + ["first"])
        second = _spec(block)
        third = _spec(recorder + ["third"])
        logged: list = []
        verdict = self._engine(first, second, third, logged=logged).pre_tool_use(
            "shell_exec", {"command": "x"}
        )
        self.assertEqual(verdict.decision, "deny")
        self.assertEqual(verdict.reason, "nope")
        self.assertEqual(len(verdict.runs), 2)
        self.assertEqual(self.calls.read_text(encoding="utf-8").split(), ["first"])
        self.assertEqual(len(logged), 2)

    def test_matchers_select_tools(self) -> None:
        block = self._logger_hook(
            "block2.py", "import sys\nsys.stderr.write('only shell')\nsys.exit(2)\n"
        )
        spec = HookSpec(
            event="PreToolUse",
            argv=tuple(block),
            matcher="shell_exec",
            timeout_s=20.0,
            on_failure="allow",
            source="project",
            origin="p",
        )
        engine = self._engine(spec)
        self.assertEqual(engine.pre_tool_use("editor_propose_edit", {}).decision, "")
        self.assertEqual(engine.pre_tool_use("shell_exec", {}).decision, "deny")

    def test_allow_is_reported_and_no_hook_means_no_opinion(self) -> None:
        allow = self._logger_hook(
            "allow.py",
            "import json\nprint(json.dumps({'permissionDecision': 'allow'}))\n",
        )
        self.assertEqual(
            self._engine(_spec(allow)).pre_tool_use("shell_exec", {}).decision, "allow"
        )
        self.assertEqual(self._engine().pre_tool_use("shell_exec", {}).decision, "")

    def test_a_failing_hook_with_on_failure_block_denies_with_a_reason(self) -> None:
        crash = self._logger_hook("crash.py", "raise SystemExit(7)\n")
        verdict = self._engine(_spec(crash, on_failure="block")).pre_tool_use(
            "shell_exec", {}
        )
        self.assertEqual(verdict.decision, "deny")
        self.assertIn("hook failed: exit code 7", verdict.reason)


if __name__ == "__main__":
    unittest.main()
