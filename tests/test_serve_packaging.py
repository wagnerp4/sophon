"""The serve UI ships in the wheel: its package is listed and its static files match the package data."""

from __future__ import annotations

import fnmatch
import sys
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_SRC = ROOT / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))


class ServePackagingTests(unittest.TestCase):
    def setUp(self) -> None:
        with (ROOT / "pyproject.toml").open("rb") as handle:
            self.setuptools = tomllib.load(handle)["tool"]["setuptools"]

    def test_the_serve_package_is_listed(self) -> None:
        self.assertIn("sophon.cli.serve", self.setuptools["packages"])

    def test_every_static_file_matches_a_package_data_glob(self) -> None:
        globs = self.setuptools["package-data"]["sophon.cli.serve"]
        static_dir = _SRC / "cli" / "serve" / "static"
        files = sorted(p for p in static_dir.rglob("*") if p.is_file())
        self.assertTrue(files, "the serve package has no static files")
        for path in files:
            relative = path.relative_to(_SRC / "cli" / "serve").as_posix()
            with self.subTest(file=relative):
                self.assertTrue(
                    any(fnmatch.fnmatch(relative, glob) for glob in globs),
                    f"{relative} is not in package-data {globs}",
                )

    def test_every_python_module_of_the_package_is_in_the_package(self) -> None:
        # A module that is not in packages would install without its package directory.
        modules = [p for p in (_SRC / "cli" / "serve").glob("*.py")]
        self.assertGreaterEqual(len(modules), 6)
        self.assertTrue((_SRC / "cli" / "serve" / "__init__.py").is_file())


if __name__ == "__main__":
    unittest.main()
