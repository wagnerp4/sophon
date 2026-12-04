"""The wheel lists its packages by hand. A folder missing there is missing from every install."""

from __future__ import annotations

import tomllib
import unittest
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]


class PackageListTests(unittest.TestCase):
    def test_every_source_folder_is_in_the_wheel(self) -> None:
        listed = set(
            tomllib.loads((_ROOT / "pyproject.toml").read_text())["tool"]["setuptools"][
                "packages"
            ]
        )
        src = _ROOT / "src"
        folders = {
            ".".join(("sophon", *folder.relative_to(src).parts))
            for folder in (src, *src.rglob("*"))
            if folder.is_dir()
            and "__pycache__" not in folder.parts
            and any(child.suffix == ".py" for child in folder.iterdir())
        }
        self.assertEqual(sorted(folders - listed), [])


if __name__ == "__main__":
    unittest.main()
