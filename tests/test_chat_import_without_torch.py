from __future__ import annotations

import subprocess
import sys
import unittest
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "src"

# Modules the light CI job does not install. Setting a sys.modules entry to None makes
# any import of that name raise ImportError, as if the package were missing.
_HEAVY_MODULES = (
    "torch",
    "transformers",
    "huggingface_hub",
    "textual",
    "httpx",
    "rich",
    "click",
    "numpy",
    "tqdm",
)

_PROBE = """
import sys
for name in sys.argv[2:]:
    sys.modules[name] = None
sys.path.insert(0, sys.argv[1])
import cli.chat  # noqa: F401
print("imported")
"""


class ChatImportWithoutHeavyStacksTests(unittest.TestCase):
    def test_cli_chat_imports_with_heavy_modules_blocked(self) -> None:
        # A subprocess keeps the blocked names out of this test run's sys.modules.
        result = subprocess.run(
            [sys.executable, "-c", _PROBE, str(_SRC), *_HEAVY_MODULES],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=120,
            check=False,
        )
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        self.assertIn("imported", result.stdout)


if __name__ == "__main__":
    unittest.main()
