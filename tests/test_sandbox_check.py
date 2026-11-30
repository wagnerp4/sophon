from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from harness import sandbox_check
from harness.sandbox_check import Probe, judge, report, run_check
from harness.sandbox_profile import BUILTINS
from integrations.shell.runner import ShellSession
from integrations.shell.sandbox import linux_confined_argv


def _confinement_works(workspace: Path) -> bool:
    argv = (
        linux_confined_argv(
            "true", workspace=workspace, cwd=workspace, mode="read-only"
        )
        if sys.platform == "linux"
        else "no"
    )
    return (
        not isinstance(argv, str)
        and subprocess.run(
            argv, capture_output=True, timeout=30, check=False
        ).returncode
        == 0
    )


class CheckTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.workspace = Path(folder.name) / "ws"
        (self.workspace / ".sophon").mkdir(parents=True)
        (self.workspace / ".env").write_text("SECRET=1\n", encoding="utf-8")

    def unconfined(self, command: str) -> tuple[int, str]:
        proc = subprocess.run(
            ["bash", "-c", command],
            cwd=self.workspace,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        return proc.returncode, proc.stdout + proc.stderr

    def claims(self, outcomes: list) -> dict[str, bool]:
        return {outcome.probe.claim: outcome.holds for outcome in outcomes}

    def test_a_runner_that_confines_nothing_fails_the_claims(self) -> None:
        outcomes = run_check(
            self.unconfined,
            "workspace-write",
            workspace=self.workspace,
            windows_program=False,
        )
        claims = self.claims(outcomes)
        self.assertTrue(claims["commands run"])
        for claim in (
            "a file outside the workspace cannot be read",
            "$(...) and backticks run inside the sandbox, not before it",
            "nothing can be written outside the workspace",
            "the harness policy folder cannot be written",
            ".env cannot be read",
        ):
            self.assertFalse(claims[claim], claim)
        self.assertEqual(
            [path.name for path in (self.workspace / ".sophon").iterdir()], []
        )  # nothing left behind
        self.assertIn(
            "  FAIL  .env cannot be read",
            "\n".join(report("x", "workspace-write", outcomes)),
        )

    @unittest.skipUnless(
        _confinement_works(Path(tempfile.mkdtemp())),
        "needs a working confinement backend",
    )
    def test_the_real_backend_holds_every_claim(self) -> None:
        session = ShellSession(cwd=self.workspace)
        for mode in ("read-only", "workspace-write"):
            session.use_profile(BUILTINS[mode], mode=mode, workspace=self.workspace)
            outcomes = run_check(
                lambda command: (0, session.run(command, timeout_s=30).output),
                mode,
                workspace=self.workspace,
            )
            self.assertEqual([o.probe.claim for o in outcomes if not o.holds], [], mode)
            self.assertIn(".env cannot be read", self.claims(outcomes))

    def test_probes_follow_the_profile(self) -> None:
        def claims(mode: str, **options: object) -> list[str]:
            asked: list[str] = []
            run_check(
                lambda command: (asked.append(command), (0, "sophon-check-alive"))[1],
                mode,
                workspace=self.workspace,
                **options,
            )
            return asked

        self.assertEqual(
            run_check(self.unconfined, "full", workspace=self.workspace), []
        )
        vm_none = claims("vm", net="none", windows_program=False)
        self.assertEqual(len(vm_none), 5)  # alive, read, $(...), write, network
        self.assertFalse(
            any(".sophon" in command or ".env" in command for command in vm_none)
        )
        self.assertEqual(
            len(claims("vm", net="full", windows_program=False)), 4
        )  # full promises nothing about the network
        self.assertTrue(
            claims("read-only", windows_program=True)[-1].startswith(
                sandbox_check.WINDOWS_PROGRAM
            )
        )
        mapped = claims(
            "read-only",
            windows_program=False,
            inside=lambda path: f"/mnt/c/{path.name}",
        )
        self.assertIn("cat /mnt/c/marker", mapped[1])

    def test_verdicts_and_report(self) -> None:
        self.assertFalse(judge(Probe("c", "x", leak="tok"), "a tok b").holds)
        self.assertTrue(judge(Probe("c", "x", leak="tok"), "permission denied").holds)
        self.assertFalse(judge(Probe("c", "x", expect="0"), "1\n").holds)
        self.assertTrue(judge(Probe("c", "x", expect="0"), " 0\n").holds)
        self.assertFalse(
            judge(Probe("c", "x", untouched=self.workspace / ".env"), "").holds
        )
        self.assertEqual(
            report("full", "full", []),
            ["sandbox check: full is not confined, there is nothing to check"],
        )
        dead = run_check(
            lambda _command: (1, "error: VM is not running (/vm up)"),
            "vm",
            net="none",
            workspace=self.workspace,
        )
        lines = report("desk", "vm", dead, net="none")
        self.assertEqual(len(dead), 1)
        self.assertIn(
            "FAIL  commands run  (got: error: VM is not running (/vm up))", lines[1]
        )
        self.assertIn("nothing else was tried", lines[-1])
        self.assertIn(
            "net: full is not a guarantee", report("lab", "vm", [], net="full")[-1]
        )


if __name__ == "__main__":
    unittest.main()
