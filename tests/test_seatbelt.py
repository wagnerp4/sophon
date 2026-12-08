"""The Seatbelt profile builder: pure, so it runs everywhere."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from integrations.shell import landlock, sandbox, seatbelt


def _temp_dir(case: unittest.TestCase, **options: str) -> Path:
    """A fresh folder, by its real path, removed when the test ends."""
    path = Path(os.path.realpath(tempfile.mkdtemp(**options)))
    case.addCleanup(shutil.rmtree, path, ignore_errors=True)
    return path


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

    def test_folders_on_the_way_to_a_protected_path_stay_in_place(self) -> None:
        text, defines = seatbelt.build(
            "workspace-write",
            workspace="/w",
            protect=("/w/.git", "/w/p/s/src", "/w/p/s/.venv", "/elsewhere/x/y"),
        )
        self.assertEqual(defines[-2:], ["A0=/w/p", "A1=/w/p/s"])
        self.assertIn('(deny file-write-unlink (literal (param "A1")))', text)
        self.assertGreater(text.index('"A0"'), text.index('"P3"'))
        read_only = seatbelt.build("read-only", workspace="/w", protect=("/w/p/s",))
        self.assertEqual(read_only[1], ["WS=/w"])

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
            text.index('(deny file-read* (subpath "/opt/homebrew/var"))'),
            text.index('(allow file-write* (subpath (param "WS")))'),
            text.index("(deny file-read* file-write*"),
            text.index("(example|sample|template)"),
            text.index('(deny file-write* (subpath (param "P0")))'),
        ]
        self.assertEqual(order, sorted(order))
        # .env is hidden wherever it is readable; examples come back in the workspace only.
        secrets = text[text.index("(deny file-read* file-write*") :]
        self.assertEqual(secrets.count('(param "WS")'), 1)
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


class WithoutFcntlTests(unittest.TestCase):
    def test_the_sandbox_module_loads_where_there_is_no_fcntl(self) -> None:
        code = (
            "import ssl, subprocess, sys\n"  # loaded first: they read the real platform
            "sys.modules['fcntl'] = None; sys.platform = 'win32'\n"
            f"sys.path.insert(0, {str(_SRC)!r})\n"
            "from integrations.shell import sandbox\n"
            "assert sandbox._on_disk('/') == '/'\n"
        )
        done = subprocess.run(
            [sys.executable, "-c", code], capture_output=True, text=True, check=False
        )
        self.assertEqual(done.returncode, 0, done.stderr[-2000:])


class RunnerTests(unittest.TestCase):
    """run_confined on macOS, with sandbox-exec and the command itself stubbed."""

    def setUp(self) -> None:
        self.ws = _temp_dir(self)
        (self.ws / ".git").mkdir()
        self.seen: list[tuple[list[str], dict[str, str]]] = []
        patches = (
            mock.patch.object(sys, "platform", "darwin"),
            mock.patch.object(seatbelt, "SANDBOX_EXEC", sys.executable),
            mock.patch.object(sandbox, "popen_captured", self.popen),
            mock.patch.dict(os.environ, {"GITHUB_TOKEN": "ghp_" + "x" * 36}),
        )
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    def popen(self, argv, *, cwd, timeout_s, env=None, isolate=False):
        self.seen.append((argv, env or {}))
        return 0, "ran"

    def run_it(self, mode: str, backend: str = "auto") -> tuple[int, str]:
        return sandbox.run_confined(
            "ls",
            workspace=self.ws,
            cwd=self.ws,
            mode=mode,
            timeout_s=5,
            backend=backend,
        )

    def test_every_host_backend_runs_under_sandbox_exec(self) -> None:
        for backend in ("auto", "bwrap", "landlock", "seatbelt"):
            self.assertEqual(self.run_it("workspace-write", backend), (0, "ran"))
        argv, env = self.seen[-1]
        self.assertEqual(argv[:2], [sys.executable, "-p"])
        self.assertEqual(argv[-3:][1:], ["-c", "ls"])
        defines = [argv[i + 1] for i, word in enumerate(argv) if word == "-D"]
        self.assertIn(f"WS={self.ws}", defines)
        protected = {d.split("=", 1)[1] for d in defines if d.startswith("P")}
        self.assertLessEqual(
            {str(self.ws / name) for name in (".git", ".sophon")}, protected
        )
        scratch = env["TMPDIR"]
        self.assertIn(f"TMP={os.path.realpath(scratch)}", defines)
        self.assertEqual(env["UV_CACHE_DIR"], os.path.join(scratch, "uv-cache"))
        self.assertEqual(env["TMPPREFIX"], os.path.join(scratch, "zsh"))
        self.assertNotIn("GITHUB_TOKEN", env)

    def test_refusals_never_run_anything(self) -> None:
        self.assertIn("not a confined shell backend", self.run_it("read-only", "vm")[1])
        with mock.patch.object(seatbelt, "SANDBOX_EXEC", str(self.ws / "missing")):
            self.assertIn("no ", self.run_it("read-only")[1])
        (self.ws / ".git").rmdir()
        (self.ws / ".git").symlink_to(self.ws / "elsewhere")
        self.assertIn(
            ".git in the workspace is a link", self.run_it("workspace-write")[1]
        )
        self.assertEqual(
            self.run_it("read-only"), (0, "ran")
        )  # nothing is written there
        self.assertEqual(len(self.seen), 1)

    def test_reads_keep_both_spellings_and_never_the_workspace_folder(self) -> None:
        tools = _temp_dir(self)
        (tools / "real").mkdir()
        (tools / "link").symlink_to(tools / "real")
        holder = str(self.ws.parent)  # a PATH entry that holds the workspace
        path = os.pathsep.join([holder, os.environ.get("PATH", "")])
        env = {"SOPHON_SANDBOX_READ": str(tools / "link"), "PATH": path}
        with mock.patch.dict(os.environ, env):
            reads = sandbox._seatbelt_reads(str(self.ws))
        self.assertIn(str(tools / "link"), reads)
        self.assertIn(str(tools / "real"), reads)
        self.assertNotIn(holder, reads)

    def test_reads_never_pass_through_the_workspace(self) -> None:
        (self.ws / "data").mkdir()
        (self.ws / "ext").symlink_to(self.ws / "data")
        outside = _temp_dir(self)
        (outside / "in").symlink_to(self.ws / "data")
        entries = os.pathsep.join(
            str(p) for p in (self.ws / "ext", outside / "in", outside)
        )
        with mock.patch.dict(os.environ, {"SOPHON_SANDBOX_READ": entries}):
            reads = sandbox._seatbelt_reads(str(self.ws))
        self.assertIn(str(outside), reads)
        self.assertFalse([r for r in reads if r.startswith(str(self.ws))])
        self.assertNotIn(str(outside / "in"), reads)

    def test_absent_build_files_of_sophon_s_checkout_cannot_be_created(self) -> None:
        own = (str(self.ws / "src"), str(self.ws / "uv.toml"), "/usr")
        with mock.patch.object(sandbox, "_OWN_CODE", own):
            self.run_it("workspace-write")
            self.assertEqual(sandbox._protected_in(self.ws), [])
        argv = self.seen[0][0]
        defines = [argv[i + 1] for i, arg in enumerate(argv) if arg == "-D"]
        protected = [d.split("=", 1)[1] for d in defines if d.startswith("P")]
        self.assertLessEqual(set(own[:2]), set(protected))

    def test_sophon_s_own_code_around_or_shadowed_in_the_workspace(self) -> None:
        with mock.patch.object(sandbox, "_OWN_CODE", (str(self.ws.parent),)):
            refused = self.run_it("workspace-write")[1]
            self.assertEqual(self.run_it("read-only"), (0, "ran"))
        self.assertIn("inside sophon's own code", refused)
        self.assertEqual(len(self.seen), 1)
        (self.ws / "sophon").mkdir()  # the user's own: left alone
        self.run_it("workspace-write")
        argv = self.seen[-1][0]
        protected = [arg.split("=", 1)[1] for arg in argv if arg.startswith("P")]
        self.assertIn(str(self.ws / "sophon.py"), protected)
        self.assertNotIn(str(self.ws / "sophon"), protected)

    @unittest.skipUnless(
        os.path.exists("/usr/bin/sandbox-exec"), "macOS folders ignore case"
    )
    def test_a_workspace_spelled_in_another_case_keeps_its_protection(self) -> None:
        other = self.ws.parent / self.ws.name.swapcase()
        self.assertTrue(other.exists() and str(other) != str(self.ws))
        own = (str(self.ws / "src"),)
        with mock.patch.object(sandbox, "_OWN_CODE", own):
            self.assertEqual(sandbox._protected_in(other, absent=True), list(own))
            sandbox.run_confined(
                "ls", workspace=other, cwd=other, mode="workspace-write", timeout_s=5
            )
        self.assertIn(f"WS={self.ws}", self.seen[-1][0])
        self.assertTrue(landlock._reaches_into(str(other / "ext"), str(self.ws)))
        (self.ws / "caf\u00e9").mkdir()  # stored one way, typed the other way
        self.assertTrue(
            landlock._reaches_into(
                str(other / "cafe\u0301" / "x"), str(self.ws / "caf\u00e9")
            )
        )
        holder = str(self.ws.parent).swapcase()
        with mock.patch.dict(os.environ, {"PATH": holder}):
            self.assertNotIn(
                os.path.realpath(holder), landlock._tool_dirs(str(self.ws))
            )
        with mock.patch.object(sandbox, "_OWN_CODE", (str(self.ws.parent),)):
            refused = sandbox.run_confined(
                "ls", workspace=other, cwd=other, mode="workspace-write", timeout_s=5
            )
        self.assertIn("inside sophon's own code", refused[1])

    def test_a_linked_venv_is_protected_as_a_link(self) -> None:
        (self.ws / "venv-real").mkdir()
        (self.ws / ".venv").symlink_to(self.ws / "venv-real")
        with mock.patch.object(sys, "prefix", str(self.ws / ".venv")):
            links = sandbox._own_links()
        self.assertIn(str(self.ws / ".venv"), links)
        with mock.patch.object(sandbox, "_OWN_LINKS", links):
            self.assertIn(
                str(self.ws / ".venv"), sandbox._protected_in(self.ws, absent=True)
            )
            self.assertNotIn(str(self.ws / ".venv"), sandbox._protected_in(self.ws))

    def test_linux_names_the_macos_backend(self) -> None:
        got = sandbox.choose_layers(
            "seatbelt", bwrap=True, landlock=True, interop=False
        )
        self.assertIn("seatbelt is the macOS sandbox", got)


if __name__ == "__main__":
    unittest.main()
