"""The root script that builds Sophon's venv inside a Terminal-Bench task container.

Pure string building: nothing here imports Harbor, so the unit tests can run the script against
stub interpreters. The venv lives under the install root, apart from the task's own Python, so a
task's packages never change what Sophon imports.
"""

from __future__ import annotations

from sophon_tb.command import INSTALL_ROOT

# Newest first. python3 comes last, so a python3.11 beside an older python3 wins.
PYTHON_CANDIDATES = ("python3.13", "python3.12", "python3.11", "python3")
MIN_PYTHON_TUPLE = "3, 11"
# Used only when no interpreter on PATH qualifies. uv downloads a managed CPython for it.
MANAGED_PYTHON = "3.12"
# Same pin as the CI workflow. A versioned installer URL keeps the bootstrap reproducible.
UV_VERSION = "0.13.9"
UV_INSTALLER_URL = f"https://astral.sh/uv/{UV_VERSION}/install.sh"


def build_install_command(install_root: str = INSTALL_ROOT) -> str:
    """The bash script that creates <install_root>/venv and installs the light dependencies.

    The first 3.11+ interpreter on PATH builds the venv. When none qualifies, the script installs
    uv under <install_root>/bin and lets uv supply a managed Python, so the trial never depends on
    the image's system Python version.
    """
    candidates = " ".join(PYTHON_CANDIDATES)
    return f"""set -euo pipefail
ROOT={install_root}
VENV="$ROOT/venv"
find_python() {{
  local candidate
  for candidate in {candidates}; do
    if command -v "$candidate" >/dev/null 2>&1 \\
      && "$candidate" -c 'import sys; sys.exit(0 if sys.version_info >= ({MIN_PYTHON_TUPLE}) else 1)' 2>/dev/null; then
      command -v "$candidate"
      return 0
    fi
  done
  return 1
}}
if [ ! -x "$VENV/bin/python" ]; then
  if py=$(find_python) && "$py" -m venv "$VENV" 2>/dev/null; then
    echo "sophon: venv built from $py" >&2
  else
    rm -rf "$VENV"
    if [ ! -x "$ROOT/bin/uv" ]; then
      command -v curl >/dev/null 2>&1 || {{ apt-get update -qq && apt-get install -y -qq curl; }}
      curl -LsSf {UV_INSTALLER_URL} | UV_INSTALL_DIR="$ROOT/bin" UV_NO_MODIFY_PATH=1 sh
    fi
    echo "sophon: no Python 3.11+ on PATH; using uv's managed Python {MANAGED_PYTHON}" >&2
    UV_PYTHON_INSTALL_DIR="$ROOT/python" "$ROOT/bin/uv" python install {MANAGED_PYTHON}
    "$ROOT/bin/uv" venv --seed --python {MANAGED_PYTHON} "$VENV"
  fi
fi
"$VENV/bin/pip" install -q "python-dotenv>=1.0.0" "pyyaml>=6.0"
"""


INSTALL_COMMAND = build_install_command()
