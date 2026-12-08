"""The Seatbelt profile builder: pure, so it runs everywhere."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from integrations.shell import seatbelt

_HOSTILE = '/Users/a/p")) (allow default) ;("'


class BuildTests(unittest.TestCase):
    def test_paths_are_parameters_never_profile_text(self) -> None:
        text, defines = seatbelt.build(
            "workspace-write",
            workspace=_HOSTILE,
            tmp=_HOSTILE + "/tmp",
            reads=(_HOSTILE + "/r",),
            protect=(_HOSTILE + "/.git",),
        )
        self.assertNotIn("/Users/a", text)
        self.assertNotIn("(allow default)", text)
        self.assertEqual(
            defines,
            [
                f"R0={_HOSTILE}/r",
                f"WS={_HOSTILE}",
                f"TMP={_HOSTILE}/tmp",
                f"P0={_HOSTILE}/.git",
            ],
        )
        for bad in ("/a\nb", "/a\0b"):
            with self.assertRaises(ValueError):
                seatbelt.build("read-only", workspace=bad)

    def test_read_only_grants_no_write_but_the_scratch_folder(self) -> None:
        text, defines = seatbelt.build(
            "read-only", workspace="/w", protect=("/w/.git",)
        )
        self.assertNotIn('(allow file-write* (subpath (param "WS")))', text)
        self.assertNotIn("P0", text)  # nothing to protect where nothing is written
        self.assertEqual(defines, ["WS=/w"])
        # Example and template files come back for reading only.
        self.assertIn("(allow file-read*\n", text)
        with_tmp = seatbelt.build("read-only", workspace="/w", tmp="/t")[0]
        self.assertIn(
            '(allow file-read* file-write* (subpath (param "TMP")))', with_tmp
        )

    def test_denials_come_after_the_grants_they_cut_into(self) -> None:
        text, _ = seatbelt.build(
            "workspace-write", workspace="/w", reads=("/r",), protect=("/w/.git",)
        )
        order = [
            text.index('(param "R0")'),
            text.index('(allow file-write* (subpath (param "WS")))'),
            text.index("(deny file-read* file-write*"),
            text.index("(example|sample|template)"),
            text.index('(deny file-write* (subpath (param "P0")))'),
        ]
        self.assertEqual(order, sorted(order))
        self.assertTrue(text.startswith("(version 1)\n(deny default)\n"))

    def test_no_network_mach_or_outside_signals_are_granted(self) -> None:
        text, _ = seatbelt.build("workspace-write", workspace="/w", reads=("/r",))
        for operation in ("network", "mach-lookup", "ipc-", "iokit", "pseudo-tty"):
            self.assertNotIn(operation, text)
        self.assertIn("(allow signal (target same-sandbox))", text)
        self.assertNotIn("(allow signal)", text)

    def test_unknown_modes_and_the_argv(self) -> None:
        for mode in ("full", "vm", ""):
            with self.assertRaises(ValueError):
                seatbelt.build(mode, workspace="/w")
        self.assertEqual(
            seatbelt.argv("(version 1)", ["WS=/w"], ["/bin/bash", "-c", "ls"]),
            [
                "/usr/bin/sandbox-exec",
                "-p",
                "(version 1)",
                "-D",
                "WS=/w",
                "--",
                "/bin/bash",
                "-c",
                "ls",
            ],
        )


if __name__ == "__main__":
    unittest.main()
