"""Double-click entries: the content for each OS, idempotent install and uninstall, and the icons."""

from __future__ import annotations

import os
import plistlib
import shlex
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from cli.native import install as entries
from cli.native.install import (
    ICO,
    PNG_1024,
    PNG_MACOS_1024,
    ForeignApp,
    LauncherSpec,
    UnsupportedPlatform,
    desktop_entry_text,
    macos_info_plist,
    posix_launcher_text,
    windows_shortcut_request,
    write_linux_entry,
    write_macos_app,
)

PYTHON = Path("/home/dev/My Projects/.venv/bin/python")
SPEC = LauncherSpec(python=PYTHON, version="0.1.0")


def _png_size(path: Path) -> tuple[int, int]:
    header = path.read_bytes()[:24]
    assert header[:8] == b"\x89PNG\r\n\x1a\n", "not a PNG"
    width, height = struct.unpack(">II", header[16:24])
    return width, height


class LauncherScriptTests(unittest.TestCase):
    def test_the_script_runs_the_installed_python_with_the_entry_point(self) -> None:
        text = posix_launcher_text(SPEC)
        self.assertTrue(text.startswith("#!/bin/sh\n"))
        exec_line = next(line for line in text.splitlines() if line.startswith("exec "))
        self.assertEqual(shlex.split(exec_line[len("exec ") :]), SPEC.launch_argv())

    def test_the_script_is_valid_shell(self) -> None:
        with tempfile.TemporaryDirectory() as scratch:
            script = Path(scratch) / "launch"
            script.write_text(posix_launcher_text(SPEC), encoding="utf-8")
            subprocess.run(["sh", "-n", str(script)], check=True, timeout=30)

    def test_the_bundle_plist_names_the_app_and_keeps_it_in_the_dock(self) -> None:
        plist = macos_info_plist("0.1.0")
        self.assertEqual(plist["CFBundleName"], "Sophon")
        self.assertEqual(plist["CFBundleExecutable"], "Sophon")
        self.assertEqual(plist["CFBundleIconFile"], "Sophon")
        self.assertEqual(plist["CFBundleIdentifier"], "dev.sophon.app")
        self.assertTrue(plist["NSHighResolutionCapable"])
        self.assertNotIn("LSUIElement", plist)
        self.assertIn("dictate", plist["NSMicrophoneUsageDescription"])
        self.assertEqual(plistlib.loads(plistlib.dumps(plist)), plist)


class MacOSAppTests(unittest.TestCase):
    def setUp(self) -> None:
        self._dir = tempfile.TemporaryDirectory()
        self.app = Path(self._dir.name) / "Applications" / "Sophon.app"
        self.icns_calls: list[tuple[Path, Path]] = []

    def tearDown(self) -> None:
        self._dir.cleanup()

    def _fake_icns(self, png: Path, icns: Path) -> None:
        self.icns_calls.append((png, icns))
        icns.write_bytes(b"icns")

    def test_the_bundle_has_the_plist_the_launcher_and_the_icon(self) -> None:
        written = write_macos_app(SPEC, self.app, make_icns=self._fake_icns)
        self.assertEqual(len(written), 3)
        plist = plistlib.loads((self.app / "Contents" / "Info.plist").read_bytes())
        self.assertEqual(plist["CFBundleExecutable"], "Sophon")
        launcher = self.app / "Contents" / "MacOS" / "Sophon"
        self.assertEqual(
            launcher.read_text(encoding="utf-8"), posix_launcher_text(SPEC)
        )
        self.assertTrue(launcher.stat().st_mode & 0o111)
        ((source, target),) = self.icns_calls
        self.assertEqual(source, PNG_MACOS_1024)
        self.assertEqual(target.name, "Sophon.icns")
        self.assertTrue((self.app / "Contents" / "Resources" / "Sophon.icns").is_file())

    def test_installing_twice_gives_the_same_bundle(self) -> None:
        write_macos_app(SPEC, self.app, make_icns=self._fake_icns)
        first = sorted(p.relative_to(self.app).as_posix() for p in self.app.rglob("*"))
        write_macos_app(SPEC, self.app, make_icns=self._fake_icns)
        second = sorted(p.relative_to(self.app).as_posix() for p in self.app.rglob("*"))
        self.assertEqual(first, second)

    def test_an_app_of_the_same_name_from_elsewhere_is_kept(self) -> None:
        contents = self.app / "Contents"
        for plist in (
            plistlib.dumps({"CFBundleIdentifier": "local.other"}),
            b"junk",
            b"<plist>",
            b"<plist><date>zz</date></plist>",
            b'<?xml version="1.0" encoding="foo"?><plist/>',
            b"<plist>" + b"<array>" * 5000 + b"</array>" * 5000 + b"</plist>",
            b" " * 1_000_001,
            None,
        ):
            with self.subTest(plist=plist):
                contents.mkdir(parents=True, exist_ok=True)
                (contents / "Info.plist").unlink(missing_ok=True)
                if plist is not None:
                    (contents / "Info.plist").write_bytes(plist)
                with self.assertRaises(ForeignApp):
                    write_macos_app(SPEC, self.app, make_icns=self._fake_icns)
                with (
                    mock.patch("sys.platform", "darwin"),
                    self.assertRaises(ForeignApp),
                ):
                    entries.uninstall(
                        home=self.app.parents[1], state_dir=self.app.parents[1]
                    )
                self.assertTrue(contents.is_dir())

    def test_a_link_named_sophon_is_left_alone(self) -> None:
        real = self.app.parent / "Elsewhere.app"
        write_macos_app(SPEC, real, make_icns=self._fake_icns)
        for target in (real, self.app.parent / "missing.app"):
            with self.subTest(target=target.name):
                self.app.unlink(missing_ok=True)
                self.app.symlink_to(target)
                with self.assertRaises(ForeignApp):
                    write_macos_app(SPEC, self.app, make_icns=self._fake_icns)
                with (
                    mock.patch("sys.platform", "darwin"),
                    self.assertRaises(ForeignApp),
                ):
                    entries.uninstall(
                        home=self.app.parents[1], state_dir=self.app.parents[1]
                    )
                self.assertTrue(self.app.is_symlink())

    @unittest.skipUnless(hasattr(os, "mkfifo"), "needs named pipes")
    def test_a_pipe_in_place_of_the_plist_does_not_block(self) -> None:
        (self.app / "Contents").mkdir(parents=True)
        os.mkfifo(self.app / "Contents" / "Info.plist")
        with self.assertRaises(ForeignApp):
            write_macos_app(SPEC, self.app, make_icns=self._fake_icns)

    def test_a_failed_install_keeps_the_earlier_app_and_leaves_no_partial_one(
        self,
    ) -> None:
        def fail(_png: Path, _icns: Path) -> None:
            raise OSError("disk full")

        with self.assertRaises(OSError):
            write_macos_app(SPEC, self.app, make_icns=fail)
        self.assertEqual(list(self.app.parent.iterdir()), [])
        write_macos_app(SPEC, self.app, make_icns=self._fake_icns)
        with self.assertRaises(OSError):
            write_macos_app(SPEC, self.app, make_icns=fail)
        self.assertEqual(list(self.app.parent.iterdir()), [self.app])
        self.assertTrue((self.app / "Contents" / "Info.plist").is_file())

    def test_a_failed_swap_puts_the_earlier_app_back(self) -> None:
        write_macos_app(SPEC, self.app, make_icns=self._fake_icns)
        rename = Path.rename

        def fail_for_the_new_app(source: Path, target: Path) -> Path:
            if source.name == self.app.name and source != self.app:
                raise OSError("no")
            return rename(source, target)

        with (
            mock.patch.object(Path, "rename", fail_for_the_new_app),
            self.assertRaises(OSError),
        ):
            write_macos_app(SPEC, self.app, make_icns=self._fake_icns)
        self.assertEqual(list(self.app.parent.iterdir()), [self.app])
        self.assertTrue((self.app / "Contents" / "MacOS" / "Sophon").is_file())

    def test_a_different_environment_replaces_the_launcher(self) -> None:
        write_macos_app(SPEC, self.app, make_icns=self._fake_icns)
        other = LauncherSpec(python=Path("/opt/other/bin/python"), version="0.2.0")
        write_macos_app(other, self.app, make_icns=self._fake_icns)
        self.assertIn(
            "/opt/other/bin/python",
            (self.app / "Contents" / "MacOS" / "Sophon").read_text(),
        )


class LinuxEntryTests(unittest.TestCase):
    def setUp(self) -> None:
        self._dir = tempfile.TemporaryDirectory()
        root = Path(self._dir.name)
        self.script_dir = root / "state" / "bin"
        self.applications = root / "home" / ".local" / "share" / "applications"
        self.icon_dir = (
            root
            / "home"
            / ".local"
            / "share"
            / "icons"
            / "hicolor"
            / "1024x1024"
            / "apps"
        )

    def tearDown(self) -> None:
        self._dir.cleanup()

    def _write(self) -> list[Path]:
        return write_linux_entry(
            SPEC,
            script_dir=self.script_dir,
            applications_dir=self.applications,
            icon_dir=self.icon_dir,
        )

    def test_the_desktop_entry_names_the_script_the_icon_and_the_window_class(
        self,
    ) -> None:
        self._write()
        text = (self.applications / "sophon.desktop").read_text(encoding="utf-8")
        for line in (
            "Type=Application",
            "Name=Sophon",
            "Icon=sophon",
            "Terminal=false",
            "StartupWMClass=Sophon",
        ):
            self.assertIn(line, text)
        self.assertIn(f"Exec={self.script_dir / 'sophon-app'}", text)

    def test_the_icon_is_the_1024_png_in_hicolor(self) -> None:
        self._write()
        icon = self.icon_dir / "sophon.png"
        self.assertEqual(icon.read_bytes(), PNG_1024.read_bytes())

    def test_a_path_with_spaces_is_quoted_in_the_entry(self) -> None:
        text = desktop_entry_text(Path("/home/me/My Apps/sophon-app"))
        self.assertIn('Exec="/home/me/My Apps/sophon-app"', text)

    def test_a_path_the_entry_cannot_quote_is_refused(self) -> None:
        with self.assertRaises(ValueError):
            desktop_entry_text(Path('/home/me/a"b/sophon-app'))

    @unittest.skipIf(
        not sys.platform.startswith("linux"), "the uninstall paths are Linux paths here"
    )
    def test_uninstall_removes_what_install_wrote_and_a_second_run_removes_nothing(
        self,
    ) -> None:
        home = Path(self._dir.name) / "home"
        state = Path(self._dir.name) / "state"
        with mock.patch.object(entries, "install", wraps=entries.install):
            written = entries.install(SPEC, home=home, state_dir=state)
        self.assertEqual(len(written), 3)
        removed = entries.uninstall(home=home, state_dir=state)
        self.assertEqual(sorted(removed), sorted(written))
        self.assertFalse(any(path.exists() for path in written))
        self.assertEqual(entries.uninstall(home=home, state_dir=state), [])


class WindowsShortcutTests(unittest.TestCase):
    def test_the_shortcut_uses_pythonw_when_it_exists(self) -> None:
        with tempfile.TemporaryDirectory() as scratch:
            folder = Path(scratch) / "Scripts"
            folder.mkdir()
            python = folder / "python.exe"
            windowless = folder / "pythonw.exe"
            python.write_text("")
            windowless.write_text("")
            command, environment = windows_shortcut_request(
                LauncherSpec(python=python, version="0.1.0"),
                Path(scratch) / "Sophon.lnk",
            )
        self.assertEqual(environment["SOPHON_LNK_TARGET"], str(windowless))
        self.assertEqual(command[0], "powershell")

    def test_paths_reach_powershell_by_environment_not_by_the_script(self) -> None:
        link = Path(
            "C:/Users/me/AppData/Roaming/Microsoft/Windows/Start Menu/Programs/Sophon.lnk"
        )
        command, environment = windows_shortcut_request(
            LauncherSpec(python=Path("C:/tools/python.exe"), version="0.1.0"), link
        )
        script = command[-1]
        self.assertEqual(environment["SOPHON_LNK_PATH"], str(link))
        self.assertNotIn(str(link), script)
        self.assertNotIn("Start Menu", script)
        self.assertIn("$env:SOPHON_LNK_PATH", script)
        self.assertEqual(environment["SOPHON_LNK_ICON"], f"{ICO},0")

    def test_the_shortcut_arguments_start_the_app_without_a_console_flag(self) -> None:
        _command, environment = windows_shortcut_request(
            LauncherSpec(python=Path("C:/tools/python.exe"), version="0.1.0"),
            Path("x.lnk"),
        )
        self.assertIn("-c", environment["SOPHON_LNK_ARGS"])
        self.assertIn("sophon.cli.terminal", environment["SOPHON_LNK_ARGS"])


@unittest.skipIf(
    not sys.platform.startswith("linux"), "the install command is tested on Linux paths"
)
class InstallCommandTests(unittest.TestCase):
    def test_install_then_uninstall_from_the_command_line(self) -> None:
        from cli.native import command as native_command

        with tempfile.TemporaryDirectory() as scratch:
            home = Path(scratch) / "home"
            state = Path(scratch) / "state"
            with (
                mock.patch.object(Path, "home", return_value=home),
                mock.patch("cli.native.state.native_state_dir", return_value=state),
            ):
                self.assertEqual(native_command.run_install(), 0)
                self.assertTrue(
                    (
                        home / ".local" / "share" / "applications" / "sophon.desktop"
                    ).exists()
                )
                self.assertEqual(native_command.run_uninstall(), 0)
                self.assertFalse(
                    (
                        home / ".local" / "share" / "applications" / "sophon.desktop"
                    ).exists()
                )
                self.assertEqual(native_command.run_uninstall(), 0)


class PlatformTests(unittest.TestCase):
    def test_an_unknown_platform_is_refused_with_a_message(self) -> None:
        with mock.patch.object(sys, "platform", "freebsd13"):
            with self.assertRaises(UnsupportedPlatform):
                entries.install(
                    SPEC, home=Path("/tmp/none"), state_dir=Path("/tmp/none")
                )
            with self.assertRaises(UnsupportedPlatform):
                entries.uninstall(home=Path("/tmp/none"), state_dir=Path("/tmp/none"))


class AssetTests(unittest.TestCase):
    def test_the_full_bleed_and_macos_icons_are_1024_pixels(self) -> None:
        self.assertEqual(_png_size(PNG_1024), (1024, 1024))
        self.assertEqual(_png_size(PNG_MACOS_1024), (1024, 1024))

    def test_the_windows_icon_is_an_ico_file(self) -> None:
        self.assertEqual(ICO.read_bytes()[:4], b"\x00\x00\x01\x00")

    def test_the_svg_mark_has_no_script_and_no_outside_reference(self) -> None:
        svg = (entries.ASSETS_DIR / "sophon.svg").read_text(encoding="utf-8")
        self.assertNotIn("<script", svg.lower())
        self.assertNotIn("http", svg.replace("http://www.w3.org/2000/svg", ""))
        self.assertIn("#8fb6ff", svg)


if __name__ == "__main__":
    unittest.main()
