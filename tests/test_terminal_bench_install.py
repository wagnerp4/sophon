"""The venv install script: which interpreter it picks, and the uv fallback. No Harbor or Docker.

The script runs under bash with PATH set to a folder of stubs only, so the host's Python never
leaks in. Each stub interpreter answers the version probe with its own verdict and records the
venv it builds, which shows which candidate the script chose.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

_PACKAGE_ROOT = Path(__file__).resolve().parents[1] / "integrations" / "terminal_bench"
if str(_PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(_PACKAGE_ROOT))

from sophon_tb.install_script import (
    MANAGED_PYTHON,
    UV_INSTALLER_URL,
    build_install_command,
)

# Tools the script and its stubs call. Everything else is deliberately missing from PATH.
_TOOLS = ("sh", "rm", "mkdir", "cat", "chmod", "cp")

# Builds a fake venv at $1 and names the interpreter that built it ($2) in created-by.
_MAKE_VENV = """make_venv() {
  mkdir -p "$1/bin"
  printf '#!/bin/sh\\nexit 0\\n' > "$1/bin/python"
  chmod +x "$1/bin/python"
  printf '#!/bin/sh\\necho "$@" >> "%s/pip.log"\\n' "$1" > "$1/bin/pip"
  chmod +x "$1/bin/pip"
  echo "$2" > "$1/created-by"
}
"""


def _python_stub(name: str, qualifies: bool) -> str:
    code = 0 if qualifies else 1
    return f"""#!/bin/sh
{_MAKE_VENV}
if [ "$1" = "-c" ]; then exit {code}; fi
if [ "$1" = "-m" ] && [ "$2" = "venv" ]; then make_venv "$3" {name}; exit 0; fi
echo "unexpected call: $*" >&2
exit 9
"""


class InstallScriptTests(unittest.TestCase):
    def setUp(self) -> None:
        if shutil.which("bash") is None:
            self.skipTest("bash is not installed")
        self._temp = tempfile.TemporaryDirectory(prefix="sophon-tb-install-")
        self.base = Path(self._temp.name)
        self.bin_dir = self.base / "path"
        self.bin_dir.mkdir()
        self.root = self.base / "installed-agent"
        for tool in _TOOLS:
            found = shutil.which(tool)
            if found is not None:
                (self.bin_dir / tool).symlink_to(found)

    def tearDown(self) -> None:
        self._temp.cleanup()

    def _stub(self, name: str, text: str) -> None:
        path = self.bin_dir / name
        path.write_text(text, encoding="utf-8")
        path.chmod(0o755)

    def _run(self) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                shutil.which("bash") or "/bin/bash",
                "-c",
                build_install_command(str(self.root)),
            ],
            env={"PATH": str(self.bin_dir)},
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )

    def _built_by(self) -> str:
        return (self.root / "venv" / "created-by").read_text(encoding="utf-8").strip()

    def test_newest_qualifying_candidate_builds_the_venv(self) -> None:
        for name in ("python3.13", "python3.12", "python3.11", "python3"):
            self._stub(name, _python_stub(name, qualifies=True))
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self._built_by(), "python3.13")

    def test_too_old_newer_candidates_are_skipped(self) -> None:
        self._stub("python3.13", _python_stub("python3.13", qualifies=False))
        self._stub("python3.12", _python_stub("python3.12", qualifies=False))
        self._stub("python3.11", _python_stub("python3.11", qualifies=True))
        self._stub("python3", _python_stub("python3", qualifies=True))
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self._built_by(), "python3.11")

    def test_python311_beats_an_older_python3(self) -> None:
        # The mteb image case: python3 is 3.10 and python3.11 is the interpreter to use.
        self._stub("python3", _python_stub("python3", qualifies=False))
        self._stub("python3.11", _python_stub("python3.11", qualifies=True))
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self._built_by(), "python3.11")

    def test_plain_python3_is_used_when_it_is_new_enough(self) -> None:
        self._stub("python3", _python_stub("python3", qualifies=True))
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self._built_by(), "python3")

    def test_pip_installs_only_into_the_sophon_venv(self) -> None:
        self._stub("python3.11", _python_stub("python3.11", qualifies=True))
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        pip_log = (self.root / "venv" / "pip.log").read_text(encoding="utf-8")
        self.assertIn("python-dotenv>=1.0.0", pip_log)
        self.assertIn("pyyaml>=6.0", pip_log)

    def test_falls_back_to_uv_managed_python_when_nothing_qualifies(self) -> None:
        self._stub("python3", _python_stub("python3", qualifies=False))
        log = self.base / "calls.log"
        uv_stub = self.base / "uv-source"
        uv_stub.write_text(
            f"""#!/bin/sh
{_MAKE_VENV}
echo "uv $*" >> "{log}"
if [ "$1" = "venv" ]; then
  for last; do :; done
  make_venv "$last" uv
fi
exit 0
""",
            encoding="utf-8",
        )
        uv_stub.chmod(0o755)
        installer = self.base / "install.sh"
        installer.write_text(
            f'mkdir -p "$UV_INSTALL_DIR"\ncp "{uv_stub}" "$UV_INSTALL_DIR/uv"\n',
            encoding="utf-8",
        )
        self._stub(
            "curl",
            f'#!/bin/sh\necho "curl $*" >> "{log}"\ncat "{installer}"\n',
        )

        result = self._run()

        self.assertEqual(result.returncode, 0, result.stderr)
        calls = log.read_text(encoding="utf-8").splitlines()
        self.assertIn(f"curl -LsSf {UV_INSTALLER_URL}", calls)
        self.assertIn(f"uv python install {MANAGED_PYTHON}", calls)
        self.assertIn(
            f"uv venv --seed --python {MANAGED_PYTHON} {self.root / 'venv'}", calls
        )
        self.assertEqual(self._built_by(), "uv")
        self.assertIn("python-dotenv", (self.root / "venv" / "pip.log").read_text())
        self.assertIn("managed Python", result.stderr)

    def test_an_existing_venv_is_kept(self) -> None:
        venv_python = self.root / "venv" / "bin" / "python"
        venv_python.parent.mkdir(parents=True)
        venv_python.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        venv_python.chmod(0o755)
        pip = self.root / "venv" / "bin" / "pip"
        pip.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        pip.chmod(0o755)
        self._stub("python3.11", _python_stub("python3.11", qualifies=True))
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.root / "venv" / "created-by").exists())


if __name__ == "__main__":
    unittest.main()
