from __future__ import annotations

import json
import shutil
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from hooks.config import HookSpec
from hooks.contract import build_payload, interpret
from hooks.runner import run_hook


def _spec(
    argv: list[str],
    *,
    event: str = "PreToolUse",
    timeout_s: float = 20.0,
    on_failure: str = "allow",
) -> HookSpec:
    return HookSpec(
        event=event,
        argv=tuple(argv),
        matcher=None,
        timeout_s=timeout_s,
        on_failure=on_failure,
        source="user",
        origin="test",
    )


class ContractTests(unittest.TestCase):
    def outcome(self, spec: HookSpec, **kwargs: object):
        base = {"exit_code": 0, "stdout": "", "stderr": "", "duration_s": 0.1}
        base.update(kwargs)
        return interpret(spec, **base)  # type: ignore[arg-type]

    def test_exit_zero_without_output_changes_nothing(self) -> None:
        result = self.outcome(_spec(["x"]))
        self.assertFalse(result.failed)
        self.assertFalse(result.blocks)
        self.assertEqual(result.decision, "")

    def test_exit_two_blocks_with_stderr_as_reason(self) -> None:
        result = self.outcome(
            _spec(["x"]), exit_code=2, stderr="  shell is off in this repo\n"
        )
        self.assertTrue(result.blocks)
        self.assertEqual(result.decision, "deny")  # PreToolUse: the block word is deny
        self.assertEqual(result.reason, "shell is off in this repo")

    def test_exit_two_without_stderr_still_has_a_reason(self) -> None:
        result = self.outcome(_spec(["x"], event="Stop"), exit_code=2)
        self.assertEqual(result.decision, "block")
        self.assertEqual(result.reason, "blocked by hook")

    def test_json_permission_decision_top_level_or_nested(self) -> None:
        top = self.outcome(
            _spec(["x"]),
            stdout=json.dumps({"permissionDecision": "deny", "reason": "no"}),
        )
        nested = self.outcome(
            _spec(["x"]),
            stdout=json.dumps({"hookSpecificOutput": {"permissionDecision": "allow"}}),
        )
        self.assertTrue(top.blocks)
        self.assertEqual(top.reason, "no")
        self.assertEqual(nested.decision, "allow")
        self.assertFalse(nested.blocks)

    def test_json_block_on_stop_and_context(self) -> None:
        result = self.outcome(
            _spec(["x"], event="Stop"),
            stdout=json.dumps(
                {
                    "decision": "block",
                    "reason": "tests not run",
                    "additionalContext": "run them",
                }
            ),
        )
        self.assertTrue(result.blocks)
        self.assertEqual(result.decision, "block")
        self.assertEqual(result.reason, "tests not run")
        self.assertEqual(result.additional_context, "run them")

    def test_failures_follow_on_failure(self) -> None:
        for stdout, stderr, exit_code in (
            ("", "boom", 1),
            ("not json", "", 0),
            ("[1]", "", 0),
        ):
            allow = self.outcome(
                _spec(["x"]), exit_code=exit_code, stdout=stdout, stderr=stderr
            )
            block = self.outcome(
                _spec(["x"], on_failure="block"),
                exit_code=exit_code,
                stdout=stdout,
                stderr=stderr,
            )
            self.assertTrue(allow.failed, stdout)
            self.assertFalse(allow.blocks, stdout)
            self.assertTrue(block.blocks, stdout)

    def test_timeout_and_start_error_are_failures(self) -> None:
        timed = self.outcome(
            _spec(["x"], timeout_s=3, on_failure="block"), timed_out=True
        )
        missing = self.outcome(
            _spec(["x"], on_failure="block"),
            exit_code=None,
            start_error="FileNotFoundError: x",
        )
        self.assertIn("timed out after 3s", timed.failure)
        self.assertTrue(timed.blocks)
        self.assertIn("could not start", missing.failure)
        self.assertTrue(missing.blocks)

    def test_bad_permission_value_is_a_failure(self) -> None:
        result = self.outcome(
            _spec(["x"]), stdout=json.dumps({"permissionDecision": "maybe"})
        )
        self.assertTrue(result.failed)

    def test_payload_is_json_safe(self) -> None:
        payload = build_payload(
            "PreToolUse",
            session_id="s",
            cwd="/r",
            tool_name="t",
            tool_input={"p": {1, 2}, "b": b"x"},
        )
        json.dumps(payload)  # must not raise
        self.assertEqual(payload["hook_event_name"], "PreToolUse")
        self.assertEqual(payload["session_id"], "s")


class RunHookTests(unittest.TestCase):
    """Real child processes running small scripted hooks."""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="sophon-hook-run-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.scripts = self.tmp / "scripts"
        self.scripts.mkdir()
        self.workdir = self.tmp / "repo"
        self.workdir.mkdir()

    def script(self, name: str, body: str) -> list[str]:
        path = self.scripts / name
        path.write_text(textwrap.dedent(body), encoding="utf-8")
        return [sys.executable, str(path)]

    def test_blocking_pre_tool_use_reads_the_payload_and_returns_a_reason(self) -> None:
        argv = self.script(
            "guard.py",
            """
            import json, sys
            payload = json.load(sys.stdin)
            if payload["tool_name"] == "shell_exec" and "rm" in payload["tool_input"].get("command", ""):
                sys.stderr.write(f"no rm in this repo ({payload['hook_event_name']})")
                sys.exit(2)
            print(json.dumps({"permissionDecision": "allow"}))
            """,
        )
        spec = _spec(argv)
        blocked = run_hook(
            spec,
            json.dumps(
                build_payload(
                    "PreToolUse",
                    session_id="s",
                    cwd=str(self.workdir),
                    tool_name="shell_exec",
                    tool_input={"command": "rm -rf x"},
                )
            ),
            cwd=self.workdir,
        )
        allowed = run_hook(
            spec,
            json.dumps(
                build_payload(
                    "PreToolUse",
                    session_id="s",
                    cwd=str(self.workdir),
                    tool_name="shell_exec",
                    tool_input={"command": "ls"},
                )
            ),
            cwd=self.workdir,
        )
        self.assertTrue(blocked.blocks)
        self.assertEqual(blocked.reason, "no rm in this repo (PreToolUse)")
        self.assertFalse(allowed.blocks)
        self.assertEqual(allowed.decision, "allow")

    def test_timeout_kills_the_hook_and_counts_as_a_failure(self) -> None:
        argv = self.script("slow.py", "import time\ntime.sleep(60)\n")
        started = time.monotonic()
        result = run_hook(
            _spec(argv, timeout_s=1.0, on_failure="block"), "{}", cwd=self.workdir
        )
        elapsed = time.monotonic() - started
        self.assertTrue(result.timed_out)
        self.assertTrue(result.blocks)
        self.assertLess(elapsed, 30.0)

    def test_timeout_with_allow_does_not_block(self) -> None:
        argv = self.script("slow2.py", "import time\ntime.sleep(60)\n")
        result = run_hook(_spec(argv, timeout_s=1.0), "{}", cwd=self.workdir)
        self.assertTrue(result.failed)
        self.assertFalse(result.blocks)

    def test_a_child_of_a_timed_out_hook_is_killed_too(self) -> None:
        marker = self.tmp / "child-alive"
        argv = self.script(
            "forks.py",
            f"""
            import subprocess, sys, time
            subprocess.Popen([sys.executable, "-c", "import time,pathlib; time.sleep(3); pathlib.Path({str(marker)!r}).write_text('x')"])
            time.sleep(60)
            """,
        )
        run_hook(_spec(argv, timeout_s=1.0), "{}", cwd=self.workdir)
        time.sleep(4)
        self.assertFalse(marker.exists())

    def test_output_is_bounded(self) -> None:
        argv = self.script("loud.py", "import sys\nsys.stdout.write('a' * 200000)\n")
        result = run_hook(_spec(argv), "{}", cwd=self.workdir)
        self.assertLessEqual(len(result.stdout), 64 * 1024)

    def test_missing_executable_is_a_failure(self) -> None:
        result = run_hook(
            _spec(["/nonexistent/hook-binary"], on_failure="block"),
            "{}",
            cwd=self.workdir,
        )
        self.assertTrue(result.failed)
        self.assertTrue(result.blocks)

    def test_confine_wraps_the_argv_and_can_refuse(self) -> None:
        seen: list[list[str]] = []

        def wrap(argv: list[str], cwd: Path):
            seen.append(list(argv))
            return [sys.executable, "-c", "import sys; sys.exit(2)"], None

        blocked = run_hook(_spec(["hook.py"]), "{}", cwd=self.workdir, confine=wrap)
        self.assertEqual(seen, [["hook.py"]])
        self.assertTrue(blocked.blocks)

        refused = run_hook(
            _spec(["hook.py"]),
            "{}",
            cwd=self.workdir,
            confine=lambda argv, cwd: "error: no sandbox",
        )
        self.assertTrue(refused.failed)
        self.assertIn("no sandbox", refused.failure)


if __name__ == "__main__":
    unittest.main()
