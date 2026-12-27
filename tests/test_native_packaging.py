"""The app extra and the native package are wired: extra, package list, and the command."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10
    import tomli as tomllib  # type: ignore[no-redef]

REPO = Path(__file__).resolve().parents[1]


class NativePackagingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        with (REPO / "pyproject.toml").open("rb") as handle:
            cls.project = tomllib.load(handle)

    def test_the_app_extra_uses_the_qt_backend_on_linux_and_the_system_webview_elsewhere(
        self,
    ) -> None:
        extra = self.project["project"]["optional-dependencies"]["app"]
        linux = [entry for entry in extra if "sys_platform == 'linux'" in entry]
        other = [entry for entry in extra if "sys_platform != 'linux'" in entry]
        self.assertEqual(len(linux), 1)
        self.assertEqual(len(other), 1)
        self.assertTrue(linux[0].startswith("pywebview[qt]>="))
        self.assertTrue(other[0].startswith("pywebview>="))

    def test_the_native_package_is_listed_for_the_wheel(self) -> None:
        packages = self.project["tool"]["setuptools"]["packages"]
        self.assertIn("sophon.cli.native", packages)

    def test_the_app_command_is_registered_next_to_serve(self) -> None:
        sys.path.insert(0, str(REPO / "src"))
        self.addCleanup(sys.path.remove, str(REPO / "src"))
        from cli.terminal import cli

        self.assertIn("app", cli.commands)
        self.assertIn("serve", cli.commands)

    def test_the_icons_ship_with_the_native_package(self) -> None:
        data = self.project["tool"]["setuptools"]["package-data"]
        self.assertIn("assets/*", data["sophon.cli.native"])

    def test_the_app_extra_is_not_in_the_base_dependencies(self) -> None:
        base = " ".join(self.project["project"].get("dependencies", []))
        self.assertNotIn("pywebview", base)


if __name__ == "__main__":
    unittest.main()
