"""Long shell output keeps its head and tail, and the full text is saved under the workspace."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from integrations.shell.runner import ShellSession, truncate_output

_LIMIT = 12_000


class TruncateOutputTests(unittest.TestCase):
    def test_short_output_is_unchanged(self) -> None:
        self.assertEqual(truncate_output("exit 0\nok"), "exit 0\nok")

    def test_long_output_keeps_head_and_tail_around_a_marker(self) -> None:
        text = "start-" + "x" * 30_000 + "-FAILED test_build_step"
        out = truncate_output(text, saved_to="/ws/.sophon/tool-output/shell-1.txt")
        self.assertTrue(out.startswith("start-"))
        self.assertTrue(out.endswith("-FAILED test_build_step"))
        self.assertIn("/ws/.sophon/tool-output/shell-1.txt", out)
        self.assertIn(f"[{len(text) - _LIMIT + 300} chars elided", out)
        self.assertLessEqual(len(out), _LIMIT + 60)

    def test_marker_says_not_saved_without_a_path(self) -> None:
        out = truncate_output("a" * 20_000)
        self.assertIn("full output: not saved", out)


class FullOutputTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.session = ShellSession(cwd=self.root)
        self.session.sandbox_workspace = (
            self.root
        )  # what the chat sets from the harness

    def _saved_files(self) -> list[Path]:
        return sorted((self.root / ".sophon" / "tool-output").glob("shell-*.txt"))

    def test_full_text_is_saved_and_its_path_is_in_the_result(self) -> None:
        text = (
            "\n".join(f"line {i}" for i in range(3000))
            + "\nFAILED tests/test_x.py::test_y\n"
        )
        out = self.session._fit(text)
        saved = self._saved_files()
        self.assertEqual(len(saved), 1)
        self.assertEqual(saved[0].read_text(encoding="utf-8"), text)
        self.assertIn(str(saved[0]), out)
        self.assertIn("FAILED tests/test_x.py::test_y", out)

    def test_short_output_writes_nothing(self) -> None:
        self.assertEqual(self.session._fit("exit 0\nok"), "exit 0\nok")
        self.assertEqual(self._saved_files(), [])

    def test_secrets_are_redacted_in_the_saved_file(self) -> None:
        secret = "sk-abcdefghijklmnop1234"
        text = f"token={secret}\n" + "y" * 20_000
        self.session._fit(text)
        saved = self._saved_files()[0].read_text(encoding="utf-8")
        self.assertNotIn(secret, saved)
        self.assertIn("[redacted]", saved)

    def test_secrets_are_redacted_in_the_text_the_model_gets(self) -> None:
        secret = "sk-abcdefghijklmnop1234"
        head_out = self.session._fit(f"token={secret}\n" + "y" * 20_000)
        short_out = self.session._fit(f"export KEY={secret}")
        self.assertNotIn(secret, head_out)
        self.assertIn("[redacted]", head_out)
        self.assertNotIn(secret, short_out)
        self.assertEqual(short_out, "export KEY=[redacted]")

    def test_a_secret_mid_output_is_gone_from_text_and_file(self) -> None:
        secret = "ghp_" + "A" * 36
        text = "a" * 20_000 + f"\nfailed with {secret}\n" + "b" * 20_000
        out = self.session._fit(text)
        self.assertNotIn(secret, out)
        self.assertEqual(
            self._saved_files()[0].read_text(encoding="utf-8").count(secret), 0
        )

    def test_a_save_failure_is_named_in_the_result(self) -> None:
        blocker = self.root / "not-a-folder"
        blocker.write_text("x", encoding="utf-8")
        self.session.sandbox_workspace = blocker  # a file cannot hold .sophon/
        out = self.session._fit("z" * 20_000)
        self.assertIn("full output: not saved (", out)
        self.assertLessEqual(len(out), _LIMIT + 120)


if __name__ == "__main__":
    unittest.main()
