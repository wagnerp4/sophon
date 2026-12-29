"""Double-click entries for the installed Sophon: a macOS app, a Windows Start Menu entry, a Linux launcher.

Each entry starts Sophon from the environment that ran `sophon-cli app --install`, so it uses the
installed code and needs no bundled Python. The writers take explicit paths, so tests run on any OS.
"""

from __future__ import annotations

import logging
import os
import plistlib
import shlex
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

APP_NAME = "Sophon"
BUNDLE_ID = "dev.sophon.app"
MICROPHONE_REASON = "Sophon writes down what you dictate. The recording stays on this computer."
_MAX_PLIST_BYTES = 1_000_000
ASSETS_DIR = Path(__file__).resolve().parent / "assets"
PNG_1024 = ASSETS_DIR / "sophon-1024.png"
PNG_MACOS_1024 = ASSETS_DIR / "sophon-macos-1024.png"
ICO = ASSETS_DIR / "sophon.ico"
# Run by the environment's own interpreter; the snippet is the same entry point `sophon-cli` uses.
# -P: the app works inside a project, and Python must not import modules from there.
LAUNCH_SNIPPET = (
    "import sys; sys.argv = ['sophon-cli', 'app', '--launcher']; "
    "from sophon.cli.terminal import main; main()"
)
ICONSET_SIZES = (
    ("icon_16x16.png", 16),
    ("icon_16x16@2x.png", 32),
    ("icon_32x32.png", 32),
    ("icon_32x32@2x.png", 64),
    ("icon_128x128.png", 128),
    ("icon_128x128@2x.png", 256),
    ("icon_256x256.png", 256),
    ("icon_256x256@2x.png", 512),
    ("icon_512x512.png", 512),
    ("icon_512x512@2x.png", 1024),
)

log = logging.getLogger(__name__)


class ForeignApp(RuntimeError):
    """Another app has the name Sophon.app; it is not this command's to replace or remove."""


class UnsupportedPlatform(RuntimeError):
    """No double-click entry is written for this operating system."""


@dataclass(frozen=True)
class LauncherSpec:
    """Which Sophon an entry starts: the interpreter of the environment that installed it."""

    python: Path
    version: str

    def launch_argv(self) -> list[str]:
        return [str(self.python), "-P", "-c", LAUNCH_SNIPPET]


def posix_launcher_text(spec: LauncherSpec) -> str:
    """A shell script that starts Sophon without a terminal window."""
    command = " ".join(shlex.quote(part) for part in spec.launch_argv())
    return (
        "#!/bin/sh\n"
        "# Written by `sophon-cli app --install`. Starts Sophon from the environment that installed it.\n"
        f"exec {command}\n"
    )


def macos_info_plist(version: str) -> dict[str, object]:
    """The bundle's Info.plist: name, identifier, icon, and a Dock presence (not a menu-bar agent)."""
    return {
        "CFBundleName": APP_NAME,
        "CFBundleDisplayName": APP_NAME,
        "CFBundleIdentifier": BUNDLE_ID,
        "CFBundleVersion": version,
        "CFBundleShortVersionString": version,
        "CFBundleExecutable": APP_NAME,
        "CFBundleIconFile": APP_NAME,
        "CFBundlePackageType": "APPL",
        "NSHighResolutionCapable": True,
        "NSMicrophoneUsageDescription": MICROPHONE_REASON,
    }


def make_icns_on_macos(png: Path, icns: Path) -> None:
    """Build an .icns from the 1024 px PNG with the system's sips and iconutil (macOS only)."""
    with tempfile.TemporaryDirectory() as scratch:
        iconset = Path(scratch) / f"{APP_NAME}.iconset"
        iconset.mkdir()
        for name, size in ICONSET_SIZES:
            subprocess.run(
                [
                    "sips",
                    "-z",
                    str(size),
                    str(size),
                    str(png),
                    "--out",
                    str(iconset / name),
                ],
                check=True,
                timeout=60,
                capture_output=True,
            )
        subprocess.run(
            ["iconutil", "-c", "icns", str(iconset), "-o", str(icns)],
            check=True,
            timeout=60,
            capture_output=True,
        )


def write_macos_app(
    spec: LauncherSpec,
    app_dir: Path,
    make_icns: Callable[[Path, Path], None] = make_icns_on_macos,
) -> list[Path]:
    """Write Sophon.app. Replaces an earlier one of the same name, so a second install is the same."""
    if app_dir.exists() or app_dir.is_symlink():
        _check_ours(app_dir)
    app_dir.parent.mkdir(parents=True, exist_ok=True)
    # Built next to its final place, so a failed install leaves neither a partial app nor no app.
    with tempfile.TemporaryDirectory(
        dir=app_dir.parent, prefix=".sophon-", ignore_cleanup_errors=True
    ) as staging:
        staged = Path(staging) / app_dir.name
        written = _write_bundle(spec, staged, make_icns)
        earlier = Path(staging) / "earlier.app"
        if app_dir.exists():
            app_dir.rename(earlier)
        try:
            staged.rename(app_dir)
        except OSError:
            if earlier.exists():
                earlier.rename(app_dir)
            raise
    return [app_dir / path.relative_to(staged) for path in written]


def _write_bundle(
    spec: LauncherSpec, bundle: Path, make_icns: Callable[[Path, Path], None]
) -> list[Path]:
    contents = bundle / "Contents"
    executable_dir = contents / "MacOS"
    resources_dir = contents / "Resources"
    executable_dir.mkdir(parents=True)
    resources_dir.mkdir(parents=True)
    plist = contents / "Info.plist"
    plist.write_bytes(plistlib.dumps(macos_info_plist(spec.version), sort_keys=True))
    launcher = executable_dir / APP_NAME
    launcher.write_text(posix_launcher_text(spec), encoding="utf-8")
    launcher.chmod(0o755)
    icns = resources_dir / f"{APP_NAME}.icns"
    make_icns(PNG_MACOS_1024, icns)
    return [plist, launcher, icns]


def _check_ours(app_dir: Path) -> None:
    """Raise ForeignApp unless app_dir is a bundle that --install wrote, not a link or a file."""
    if app_dir.is_symlink() or _bundle_id(app_dir) != BUNDLE_ID:
        raise ForeignApp(
            f"{app_dir} was not made by `sophon-cli app --install`. Rename or move it, then try again."
        )


def _bundle_id(app_dir: Path) -> object:
    """The bundle's identifier, or None when its Info.plist is missing, too large or damaged."""
    path = app_dir / "Contents" / "Info.plist"
    try:
        # A pipe would block the read, and no Info.plist of ours is near the limit.
        if not path.is_file() or path.stat().st_size > _MAX_PLIST_BYTES:
            return None
        plist = plistlib.loads(path.read_bytes())
    except Exception as exc:  # noqa: BLE001
        # plistlib raises many types on damaged input (AttributeError, LookupError, RecursionError).
        # Not knowing the owner is safe: the caller then refuses to touch the app.
        log.warning("could not read %s: %s", path, exc)
        return None
    return plist.get("CFBundleIdentifier") if isinstance(plist, dict) else None


def write_linux_entry(
    spec: LauncherSpec,
    *,
    script_dir: Path,
    applications_dir: Path,
    icon_dir: Path,
) -> list[Path]:
    """A launcher script, a desktop entry in the applications menu, and the icon in hicolor."""
    script_dir.mkdir(parents=True, exist_ok=True)
    script = script_dir / "sophon-app"
    script.write_text(posix_launcher_text(spec), encoding="utf-8")
    script.chmod(0o755)
    icon_dir.mkdir(parents=True, exist_ok=True)
    icon = icon_dir / "sophon.png"
    shutil.copyfile(PNG_1024, icon)
    applications_dir.mkdir(parents=True, exist_ok=True)
    desktop = applications_dir / "sophon.desktop"
    desktop.write_text(desktop_entry_text(script), encoding="utf-8")
    return [script, icon, desktop]


def desktop_entry_text(script: Path) -> str:
    """The desktop entry. StartupWMClass matches the window's class so the menu shows the same icon."""
    exec_path = str(script)
    if any(character in exec_path for character in '"\\`$%'):
        raise ValueError(
            "the launcher path has a character a desktop entry cannot quote"
        )
    quoted = f'"{exec_path}"' if " " in exec_path else exec_path
    return (
        "[Desktop Entry]\n"
        "Type=Application\n"
        f"Name={APP_NAME}\n"
        "Comment=Chat and coding workspace on this machine\n"
        f"Exec={quoted}\n"
        "Icon=sophon\n"
        "Terminal=false\n"
        "Categories=Development;Utility;\n"
        f"StartupWMClass={APP_NAME}\n"
        "StartupNotify=true\n"
    )


SHORTCUT_SCRIPT = (
    "$shell = New-Object -ComObject WScript.Shell; "
    "$link = $shell.CreateShortcut($env:SOPHON_LNK_PATH); "
    "$link.TargetPath = $env:SOPHON_LNK_TARGET; "
    "$link.Arguments = $env:SOPHON_LNK_ARGS; "
    "$link.WorkingDirectory = $env:SOPHON_LNK_WORKDIR; "
    "$link.IconLocation = $env:SOPHON_LNK_ICON; "
    "$link.Description = 'Sophon'; "
    "$link.Save()"
)


def windows_shortcut_request(
    spec: LauncherSpec, link: Path
) -> tuple[list[str], dict[str, str]]:
    """The PowerShell command and its environment. Paths go in the environment, never the script."""
    target = spec.python
    windowless = target.with_name("pythonw.exe")
    if windowless.exists():
        target = windowless
    arguments = f'-P -c "{LAUNCH_SNIPPET}"'
    command = [
        "powershell",
        "-NoProfile",
        "-NonInteractive",
        "-Command",
        SHORTCUT_SCRIPT,
    ]
    environment = {
        "SOPHON_LNK_PATH": str(link),
        "SOPHON_LNK_TARGET": str(target),
        "SOPHON_LNK_ARGS": arguments,
        "SOPHON_LNK_WORKDIR": str(Path.home()),
        "SOPHON_LNK_ICON": f"{ICO},0",
    }
    return command, environment


def windows_start_menu_link() -> Path:
    """The Start Menu entry for the current user."""
    appdata = os.environ.get("APPDATA", "").strip()
    if not appdata:
        raise UnsupportedPlatform(
            "APPDATA is not set; cannot find the Start Menu folder"
        )
    return (
        Path(appdata)
        / "Microsoft"
        / "Windows"
        / "Start Menu"
        / "Programs"
        / f"{APP_NAME}.lnk"
    )


def write_windows_shortcut(spec: LauncherSpec, link: Path) -> list[Path]:
    """Create the Start Menu shortcut with PowerShell and WScript.Shell (Windows only)."""
    command, environment = windows_shortcut_request(spec, link)
    link.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        command,
        env={**os.environ, **environment},
        check=True,
        timeout=120,
        capture_output=True,
    )
    return [link]


def install(spec: LauncherSpec, *, home: Path, state_dir: Path) -> list[Path]:
    """Write the double-click entry for this operating system. Returns the files written."""
    if sys.platform == "darwin":
        return write_macos_app(spec, home / "Applications" / f"{APP_NAME}.app")
    if sys.platform.startswith("linux"):
        return write_linux_entry(
            spec,
            script_dir=state_dir / "bin",
            applications_dir=home / ".local" / "share" / "applications",
            icon_dir=home
            / ".local"
            / "share"
            / "icons"
            / "hicolor"
            / "1024x1024"
            / "apps",
        )
    if sys.platform == "win32":
        return write_windows_shortcut(spec, windows_start_menu_link())
    raise UnsupportedPlatform(f"no double-click entry for {sys.platform}")


def uninstall(*, home: Path, state_dir: Path) -> list[Path]:
    """Remove what install() wrote. Missing files are skipped, so a second uninstall removes nothing."""
    removed: list[Path] = []
    if sys.platform == "darwin":
        candidates = [home / "Applications" / f"{APP_NAME}.app"]
    elif sys.platform.startswith("linux"):
        candidates = [
            state_dir / "bin" / "sophon-app",
            home / ".local" / "share" / "applications" / "sophon.desktop",
            home
            / ".local"
            / "share"
            / "icons"
            / "hicolor"
            / "1024x1024"
            / "apps"
            / "sophon.png",
        ]
    elif sys.platform == "win32":
        candidates = [windows_start_menu_link()]
    else:
        raise UnsupportedPlatform(f"no double-click entry for {sys.platform}")
    for path in candidates:
        if not path.exists() and not path.is_symlink():
            continue
        if sys.platform == "darwin":
            _check_ours(path)
            shutil.rmtree(path)
        else:
            path.unlink()
        removed.append(path)
    return removed
