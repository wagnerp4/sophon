from __future__ import annotations

import base64
import os
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from integrations.shell import landlock, sandbox
from integrations.shell.runner import ShellSession
from integrations.shell.sandbox import bwrap_argv, confined_env

_LAUNCHER = _SRC / "integrations" / "shell" / "landlock.py"
_HAS_LANDLOCK = landlock.abi_version() >= 1
_CMD_EXE = Path("/mnt/c/Windows/System32/cmd.exe")


def _bwrap_works() -> bool:
    if not shutil.which("bwrap"):
        return False
    probe = ["bwrap", "--unshare-all", "--ro-bind", "/", "/", "true"]
    return subprocess.run(probe, capture_output=True, check=False).returncode == 0


def _launch(
    mode: str,
    workspace: Path,
    script: str,
    *,
    tmp: Path | None = None,
    env: dict | None = None,
):
    argv = [
        sys.executable,
        "-I",
        "-S",
        str(_LAUNCHER),
        "--mode",
        mode,
        "--workspace",
        str(workspace),
    ]
    if tmp is not None:
        argv += ["--tmp", str(tmp)]
    return subprocess.run(
        [*argv, "--", "/bin/sh", "-c", script],
        cwd=workspace,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


def _in_child(body) -> int:
    """Run body in a forked child, because a Landlock ruleset cannot be lifted again."""
    pid = os.fork()
    if pid == 0:
        try:
            os._exit(int(body()))
        except BaseException:  # noqa: BLE001 - a forked child must exit here, never unwind into the test runner
            os._exit(70)
    return os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1])


def _can_write(path: Path) -> bool:
    try:
        path.write_text("x", encoding="utf-8")
    except OSError:
        return False
    return True


class HandledRightsTests(unittest.TestCase):
    def test_handled_set_grows_with_the_abi(self) -> None:
        self.assertFalse(landlock.handled_fs(1) & (landlock.REFER | landlock.TRUNCATE))
        self.assertTrue(landlock.handled_fs(2) & landlock.REFER)
        self.assertTrue(landlock.handled_fs(3) & landlock.TRUNCATE)
        self.assertTrue(landlock.handled_fs(1) & landlock.WRITE_FILE)


class PlanTests(unittest.TestCase):
    def test_secret_file_names(self) -> None:
        self.assertTrue(landlock.is_hidden_name(".env"))
        self.assertTrue(landlock.is_hidden_name(".env.local"))
        for visible in (".env.example", ".envrc", "env", "a.env"):
            self.assertFalse(landlock.is_hidden_name(visible), visible)

    def test_rules_attach_to_entries_not_to_the_workspace_root(self) -> None:
        workspace = Path(tempfile.mkdtemp())
        (workspace / "a.txt").write_text("x", encoding="utf-8")
        (workspace / ".env").write_text("SECRET=1", encoding="utf-8")
        (workspace / ".sophon").mkdir()
        (workspace / "link").symlink_to(tempfile.mkdtemp())
        rules = dict(landlock.plan("workspace-write", str(workspace)))
        self.assertEqual(rules[str(workspace)], landlock.READ_DIR)
        self.assertNotIn(str(workspace / ".env"), rules)
        self.assertEqual(rules[str(workspace / ".sophon")], landlock.READ)
        self.assertEqual(rules[str(workspace / "link")], landlock.READ)
        self.assertEqual(
            rules[str(workspace / "a.txt")], landlock.READ | landlock.WRITE
        )
        read_only = dict(landlock.plan("read-only", str(workspace)))
        self.assertEqual(read_only[str(workspace / "a.txt")], landlock.READ)
        self.assertNotIn("/", rules)


class FilesystemTypeTests(unittest.TestCase):
    MOUNTINFO = (
        "29 1 8:48 / / rw - ext4 /dev/sdd rw\n"
        "248 94 0:72 / /mnt/c rw,noatime - 9p C:\\134 rw,aname=drvfs\n"
        "250 29 0:80 / /home/me/my\\040disk rw - xfs /dev/sde rw\n"
    )

    def test_longest_mount_point_wins(self) -> None:
        self.assertEqual(
            landlock.filesystem_type("/mnt/c/Users/x", self.MOUNTINFO), "9p"
        )
        self.assertEqual(landlock.filesystem_type("/mnt/cdrom", self.MOUNTINFO), "ext4")
        self.assertEqual(
            landlock.filesystem_type("/home/me/my disk/a", self.MOUNTINFO), "xfs"
        )

    @unittest.skipUnless(
        _HAS_LANDLOCK and landlock.filesystem_type("/mnt/c") == "9p",
        "needs WSL with C: mounted",
    )
    def test_launcher_refuses_a_windows_drive_even_from_inside_it(self) -> None:
        folder = "/mnt/c/Windows/System32/drivers/etc"
        argv = [
            sys.executable,
            "-I",
            "-S",
            str(_LAUNCHER),
            "--mode",
            "read-only",
            "--workspace",
            folder,
        ]
        result = subprocess.run(
            [*argv, "--", "/bin/sh", "-c", "echo ran"],
            cwd=folder,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, landlock.EXIT_REFUSED)
        self.assertNotIn("ran", result.stdout)


@unittest.skipUnless(_HAS_LANDLOCK, "needs a kernel with Landlock")
class RestrictTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = Path(tempfile.mkdtemp())
        self.inside = tmp / "inside"
        self.outside = tmp / "outside"
        self.inside.mkdir()
        self.outside.mkdir()
        self.victim = self.outside / "victim.txt"
        self.victim.write_text("original\n", encoding="utf-8")

    def test_read_rule_alone_denies_every_write(self) -> None:
        def body() -> int:
            landlock.restrict([("/", landlock.READ)])
            readable = self.victim.read_text(encoding="utf-8") == "original\n"
            return 0 if readable and not _can_write(self.inside / "a.txt") else 1

        self.assertEqual(_in_child(body), 0)

    def test_write_rule_stops_at_its_directory(self) -> None:
        def body() -> int:
            landlock.restrict(
                [
                    ("/", landlock.READ),
                    (str(self.inside), landlock.READ | landlock.WRITE),
                ]
            )
            escaped = _can_write(self.outside / "b.txt")
            try:
                os.truncate(self.victim, 0)
                escaped = True
            except OSError:
                pass
            return 0 if _can_write(self.inside / "a.txt") and not escaped else 1

        self.assertEqual(_in_child(body), 0)
        self.assertEqual(self.victim.read_text(encoding="utf-8"), "original\n")

    def test_file_rule_grants_only_that_file(self) -> None:
        def body() -> int:
            landlock.restrict(
                [
                    ("/", landlock.READ),
                    (str(self.victim), landlock.READ | landlock.WRITE),
                ]
            )
            return (
                0
                if _can_write(self.victim)
                and not _can_write(self.outside / "other.txt")
                else 1
            )

        self.assertEqual(_in_child(body), 0)


@unittest.skipUnless(_HAS_LANDLOCK, "needs a kernel with Landlock")
class LauncherTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = Path(tempfile.mkdtemp())
        self.workspace = tmp / "ws"
        self.outside = tmp / "outside"
        (self.workspace / "src").mkdir(parents=True)
        self.outside.mkdir()
        self.victim = self.outside / "victim.txt"
        self.victim.write_text("original\n", encoding="utf-8")

    def test_read_only_blocks_every_write(self) -> None:
        script = f"echo x > src/in.txt; echo x > {self.outside}/new.txt; echo ran"
        result = _launch("read-only", self.workspace, script)
        self.assertIn("ran", result.stdout)
        self.assertFalse((self.workspace / "src" / "in.txt").exists())
        self.assertFalse((self.outside / "new.txt").exists())

    def test_workspace_write_stops_at_the_workspace(self) -> None:
        script = f"echo x > src/in.txt; echo x > {self.outside}/new.txt; truncate -s 0 {self.victim}; : > {self.victim}"
        _launch("workspace-write", self.workspace, script)
        self.assertTrue((self.workspace / "src" / "in.txt").exists())
        self.assertFalse((self.outside / "new.txt").exists())
        self.assertEqual(self.victim.read_text(encoding="utf-8"), "original\n")

    def test_workspace_reads_and_dev_null_keep_working(self) -> None:
        (self.workspace / "src" / "a.txt").write_text("hello\n", encoding="utf-8")
        script = f"cat src/a.txt && echo x > /dev/null && echo ok; cat {self.victim}"
        result = _launch("read-only", self.workspace, script)
        self.assertEqual(result.stdout.split(), ["hello", "ok"])

    def test_bad_arguments_refuse_without_running(self) -> None:
        result = _launch("full", self.workspace, f"touch {self.outside}/ran")
        self.assertEqual(result.returncode, landlock.EXIT_REFUSED)
        self.assertIn("sandbox unavailable", result.stderr)
        self.assertFalse((self.outside / "ran").exists())

    def test_abi_flag_reports_the_probe(self) -> None:
        out = subprocess.run(
            [sys.executable, "-I", "-S", str(_LAUNCHER), "--abi"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(int(out.stdout), landlock.abi_version())


@unittest.skipUnless(_HAS_LANDLOCK, "needs a kernel with Landlock")
class PolicyTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = Path(tempfile.mkdtemp())
        self.workspace = tmp / "ws"
        self.home = tmp / "home"
        self.scratch = tmp / "scratch"
        for folder in ("src", ".sophon", ".git/hooks"):
            (self.workspace / folder).mkdir(parents=True)
        for folder in (".ssh", ".local/bin", ".cargo"):
            (self.home / folder).mkdir(parents=True)
        (self.home / ".cargo" / "credentials.toml").write_text(
            "PRIVATE\n", encoding="utf-8"
        )
        (self.home / ".gitconfig").write_text(
            "[user]\n\tname = GITNAME\n", encoding="utf-8"
        )
        self.scratch.mkdir()
        self.policy = self.workspace / ".sophon" / "harness.yaml"
        self.policy.write_text("sandbox: read-only\n", encoding="utf-8")
        (self.workspace / ".env").write_text("SECRET=1\n", encoding="utf-8")
        (self.workspace / ".env.example").write_text("EXAMPLE=\n", encoding="utf-8")
        (self.home / ".ssh" / "id_test").write_text("PRIVATE\n", encoding="utf-8")
        (self.home / ".local" / "bin" / "tool").write_text("TOOL\n", encoding="utf-8")

    def _launch(self, script: str):
        env = {**os.environ, "HOME": str(self.home)}
        return _launch(
            "workspace-write", self.workspace, script, tmp=self.scratch, env=env
        )

    def test_the_workspace_on_path_does_not_uncover_its_secrets(self) -> None:
        # A PATH entry is readable as a tool directory. "." or the workspace itself must not be one:
        # a read rule on the workspace root would lift the hiding of .env.
        for entry in (".", "", str(self.workspace), str(self.workspace.parent)):
            path = os.environ.get("PATH", "") + os.pathsep + entry
            env = {**os.environ, "HOME": str(self.home), "PATH": path}
            result = _launch(
                "workspace-write", self.workspace, "cat .env", tmp=self.scratch, env=env
            )
            self.assertNotIn("SECRET", result.stdout, repr(entry))

    def test_secrets_and_the_rest_of_home_are_unreadable(self) -> None:
        hidden = "cat .env; cat $HOME/.ssh/id_test; cat $HOME/.cargo/credentials.toml"
        result = self._launch(
            hidden
            + "; cat .env.example; cat $HOME/.local/bin/tool; grep -c GITNAME $HOME/.gitconfig"
        )
        self.assertNotIn("SECRET", result.stdout)
        self.assertNotIn("PRIVATE", result.stdout)
        self.assertEqual(result.stdout.split(), ["EXAMPLE=", "TOOL", "1"])

    def test_policy_and_git_are_readable_but_never_writable(self) -> None:
        script = (
            "echo 'sandbox: full' > .sophon/harness.yaml; echo x > .sophon/harness.local.yaml;"
            " echo x > .git/hooks/pre-commit; rm -rf .sophon; cat .sophon/harness.yaml"
        )
        result = self._launch(script)
        self.assertEqual(result.stdout.strip(), "sandbox: read-only")
        self.assertEqual(
            self.policy.read_text(encoding="utf-8"), "sandbox: read-only\n"
        )
        self.assertFalse((self.workspace / ".sophon" / "harness.local.yaml").exists())
        self.assertFalse((self.workspace / ".git" / "hooks" / "pre-commit").exists())

    def test_no_new_entry_at_the_root_but_subfolders_and_scratch_work(self) -> None:
        script = f"echo x > top.txt; mkdir build; echo x > src/ok.txt; echo x > {self.scratch}/t && echo scratch-ok"
        result = self._launch(script)
        self.assertFalse((self.workspace / "top.txt").exists())
        self.assertFalse((self.workspace / "build").exists())
        self.assertTrue((self.workspace / "src" / "ok.txt").exists())
        self.assertIn("scratch-ok", result.stdout)

    def test_refuses_when_the_rules_do_not_reach_the_workspace(self) -> None:
        def body() -> int:
            os.dup2(
                os.open(os.devnull, os.O_WRONLY), 2
            )  # the refusal message is expected
            landlock.plan = lambda *args, **kwargs: [("/usr", landlock.READ)]
            argv = [
                "--mode",
                "read-only",
                "--workspace",
                str(self.workspace),
                "--",
                "/bin/sh",
                "-c",
                "exit 0",
            ]
            return landlock.main(argv)

        self.assertEqual(_in_child(body), landlock.EXIT_REFUSED)


class BwrapTests(unittest.TestCase):
    def setUp(self) -> None:
        self.workspace = Path(tempfile.mkdtemp()) / "ws"
        for folder in ("src", ".git/hooks"):
            (self.workspace / folder).mkdir(parents=True)
        (self.workspace / ".env").write_text("SECRET=1\n", encoding="utf-8")
        (self.workspace / ".env.example").write_text("EXAMPLE=\n", encoding="utf-8")

    def _argv(self, mode: str, script: str = "true") -> list[str]:
        return bwrap_argv(
            ["/bin/sh", "-c", script],
            workspace=self.workspace,
            cwd=self.workspace,
            mode=mode,
            path_map=str,
        )

    def _run(self, mode: str, script: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            self._argv(mode, script),
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )

    def test_argv_isolates_and_binds_policy_and_secrets(self) -> None:
        ws = str(self.workspace)
        joined = " ".join(self._argv("workspace-write"))
        for expected in (
            "--new-session --unshare-all --ro-bind / / --dev /dev --proc /proc --tmpfs /tmp --tmpfs /run",
            f"--bind {ws} {ws}",
            f"--ro-bind /dev/null {ws}/.env ",
            f"--ro-bind {ws}/.sophon {ws}/.sophon",
            f"--ro-bind {ws}/.git {ws}/.git",
        ):
            self.assertIn(expected, joined)
        self.assertNotIn(".env.example", joined)
        read_only = " ".join(self._argv("read-only"))
        self.assertIn(f"--ro-bind {ws} {ws}", read_only)
        self.assertIn(f"--ro-bind /dev/null {ws}/.env ", read_only)

    def test_argv_empties_home_and_the_windows_drives(self) -> None:
        ws = str(self.workspace)
        options = {
            "workspace": self.workspace,
            "cwd": self.workspace,
            "mode": "read-only",
            "path_map": str,
            "home": "/home/u",
        }
        joined = " ".join(
            bwrap_argv(
                ["true"],
                keep=("/home/u/venv",),
                env={"HOME": "/home/u", "PATH": "/usr/bin"},
                **options,
            )
        )
        for expected in (
            "--tmpfs /home/u --tmpfs /mnt --ro-bind-try /home/u/.local/bin /home/u/.local/bin",
            "--ro-bind-try /home/u/.gitconfig /home/u/.gitconfig",
            "--ro-bind-try /home/u/venv /home/u/venv",
            "--clearenv --setenv HOME /home/u --setenv PATH /usr/bin",
        ):
            self.assertIn(expected, joined)
        self.assertNotIn(".ssh", joined)
        self.assertLess(
            joined.index("--tmpfs /home/u"), joined.index(f"--ro-bind {ws} {ws}")
        )  # a workspace in there comes back
        plain = " ".join(bwrap_argv(["true"], mnt=False, **options))
        self.assertNotIn("/mnt", plain)
        self.assertNotIn("--clearenv", plain)

    @unittest.skipUnless(_bwrap_works(), "needs bubblewrap with user namespaces")
    def test_a_command_finds_its_tools_and_nothing_else_at_home(self) -> None:
        home = self.workspace.parent / "home"
        for folder in (".ssh", ".local/bin", "other-project", "ws/src"):
            (home / folder).mkdir(parents=True)
        (home / ".ssh" / "id_ed25519").write_text("PRIVATE KEY\n", encoding="utf-8")
        (home / "other-project" / "notes.txt").write_text(
            "NOT YOURS\n", encoding="utf-8"
        )
        (home / "ws" / "src" / "a.txt").write_text("workspace file\n", encoding="utf-8")
        tool = home / ".local" / "bin" / "tool"
        tool.write_text("#!/bin/sh\necho tool-ran\n", encoding="utf-8")
        tool.chmod(0o755)
        script = f"ls -A {home} | sort | tr '\\n' ' '; cat {home}/.ssh/id_ed25519 {home}/other-project/notes.txt; {tool}; cat src/a.txt; ls -A /mnt | wc -l"
        argv = bwrap_argv(
            ["/bin/sh", "-c", script], workspace=home / "ws", cwd=home / "ws", mode="read-only", path_map=str,
            home=str(home), mnt=os.path.isdir("/mnt"),
        )  # fmt: skip
        result = subprocess.run(
            argv, capture_output=True, text=True, timeout=60, check=False
        )
        self.assertEqual(
            result.stdout.splitlines(), [".local ws tool-ran", "workspace file", "0"]
        )
        self.assertNotIn("PRIVATE KEY", result.stdout + result.stderr)

    @unittest.skipUnless(_bwrap_works(), "needs bubblewrap with user namespaces")
    def test_devices_work_while_policy_and_secrets_hold(self) -> None:
        script = (
            "echo x > /dev/null && echo dev-ok; echo t > /tmp/t && echo tmp-ok; cat .env; echo z > src/ok.txt;"
            " echo y > .sophon/harness.local.yaml; echo h > .git/hooks/pre-commit"
        )
        result = self._run("workspace-write", script)
        self.assertEqual(result.stdout.split(), ["dev-ok", "tmp-ok"])
        self.assertTrue((self.workspace / "src" / "ok.txt").exists())
        self.assertFalse((self.workspace / ".sophon" / "harness.local.yaml").exists())
        self.assertFalse((self.workspace / ".git" / "hooks" / "pre-commit").exists())

    @unittest.skipUnless(_bwrap_works(), "needs bubblewrap with user namespaces")
    def test_processes_outside_are_out_of_reach(self) -> None:
        victim = subprocess.Popen(["sleep", "30"])
        self.addCleanup(victim.wait)
        self.addCleanup(victim.kill)
        result = self._run(
            "read-only",
            f"kill -9 {victim.pid}; ls /proc | grep -c '^[0-9]'; echo x > src/no.txt",
        )
        self.assertIsNone(victim.poll())
        self.assertLess(int(result.stdout.split()[0]), 10)
        self.assertFalse((self.workspace / "src" / "no.txt").exists())

    @unittest.skipUnless(
        _bwrap_works() and _CMD_EXE.is_file(), "needs bubblewrap on WSL"
    )
    def test_windows_programs_cannot_be_started_from_wsl(self) -> None:
        result = self._run("read-only", f"{_CMD_EXE} /c echo ESCAPED")
        self.assertNotIn("ESCAPED", result.stdout)


class ChooseLayersTests(unittest.TestCase):
    def test_table(self) -> None:
        both, only_bwrap, only_landlock, none = (
            (True, True),
            (True, False),
            (False, True),
            (False, False),
        )
        cases = [
            ("auto", both, False, ("bwrap", "landlock")),
            ("auto", only_bwrap, False, ("bwrap",)),
            ("auto", only_landlock, False, ("landlock",)),
            ("auto", only_landlock, True, "interop"),
            ("auto", none, False, "needs bubblewrap"),
            ("bwrap", both, False, ("bwrap", "landlock")),
            ("bwrap", only_landlock, False, "wants bubblewrap"),
            ("landlock", both, True, "interop"),
            ("landlock", both, False, ("landlock",)),
            ("landlock", only_bwrap, False, "wants Landlock"),
            ("vm", both, False, "not a confined shell backend"),
        ]
        for want, (bwrap, ll), interop, expected in cases:
            got = sandbox.choose_layers(want, bwrap=bwrap, landlock=ll, interop=interop)
            if isinstance(expected, tuple):
                self.assertEqual(got, expected, (want, bwrap, ll, interop))
            else:
                self.assertIsInstance(got, str)
                self.assertIn(expected, got)

    def test_windows_route_refuses_landlock_only(self) -> None:
        workspace = Path(tempfile.mkdtemp())
        message = sandbox.windows_confined_argv(
            "ls",
            workspace=workspace,
            cwd=workspace,
            mode="read-only",
            backend="landlock",
        )
        self.assertTrue(message.startswith("error: sandbox unavailable"))


class BackendChoiceTests(unittest.TestCase):
    def _choose(self, *, bwrap: str | None, layered: bool, interop: bool = False):
        workspace = Path(tempfile.mkdtemp())
        with (
            patch.object(sandbox.shutil, "which", return_value=bwrap),
            patch.object(sandbox, "landlock_usable", return_value=layered),
            patch.object(sandbox, "wsl_interop_enabled", return_value=interop),
        ):
            return sandbox.linux_confined_argv(
                "true", workspace=workspace, cwd=workspace, mode="read-only"
            )

    def test_bubblewrap_wraps_the_landlock_launcher(self) -> None:
        argv = self._choose(bwrap="/usr/bin/bwrap", layered=True)
        self.assertEqual(argv[0], "/usr/bin/bwrap")
        self.assertIn(str(_LAUNCHER), argv[argv.index("--chdir") :])

    def test_launcher_can_read_the_running_venv(self) -> None:
        with (
            patch.object(sandbox.sys, "prefix", "/opt/venv"),
            patch.object(sandbox.sys, "base_prefix", "/usr"),
        ):
            argv = sandbox.landlock_argv(
                "true", workspace=Path(tempfile.mkdtemp()), mode="read-only"
            )
        self.assertIn("/opt/venv", argv[argv.index("--read") + 1])

    def test_each_backend_runs_alone_when_the_other_is_missing(self) -> None:
        self.assertEqual(self._choose(bwrap=None, layered=True)[3], str(_LAUNCHER))
        alone = self._choose(bwrap="/usr/bin/bwrap", layered=False)
        self.assertEqual(
            alone[-3:], ["bash", "-c", "true"]
        )  # no login shell: the home directory is empty in there
        self.assertNotIn(str(_LAUNCHER), alone)

    def test_fails_closed_without_a_backend_or_with_wsl_interop_and_no_bubblewrap(
        self,
    ) -> None:
        for kwargs in (
            {"bwrap": None, "layered": False},
            {"bwrap": None, "layered": True, "interop": True},
        ):
            result = self._choose(**kwargs)
            self.assertIsInstance(result, str)
            self.assertTrue(result.startswith("error: sandbox unavailable"), result)

    @unittest.skipUnless(landlock.abi_version() >= 4, "needs Landlock ABI 4")
    def test_usable_probe_accepts_a_local_workspace(self) -> None:
        self.assertTrue(sandbox.landlock_usable(Path(tempfile.mkdtemp())))


def _decoded(argv: list[str]) -> str:
    """The script a wsl.exe argv carries."""
    return base64.b64decode(argv[6].split()[2]).decode("utf-8")


class WindowsRouteTests(unittest.TestCase):
    def _argv(self, home: str = "/home/u"):
        workspace = Path(tempfile.mkdtemp())
        with (
            patch.object(sandbox, "_which_bwrap_wsl", return_value=True),
            patch.object(sandbox, "wsl_home", return_value=home),
            patch.dict(os.environ, {"SOPHON_WSL_DISTRO": "Arch"}),
        ):
            return sandbox.windows_confined_argv(
                "ls", workspace=workspace, cwd=workspace, mode="read-only"
            )

    def test_wsl_distro_comes_from_the_environment(self) -> None:
        argv = self._argv()
        self.assertEqual(argv[:6], ["wsl.exe", "-d", "Arch", "--exec", "bash", "-lc"])
        self.assertIn("'--unshare-all'", _decoded(argv))
        self.assertIn("'--tmpfs' '/run'", _decoded(argv))

    def test_nothing_in_a_command_is_left_for_an_outer_shell(self) -> None:
        # `wsl.exe -- CMD` runs the command line through a shell first. A $(...) in a confined command
        # ran there, outside bubblewrap. Behind --exec, and base64-encoded, nothing is left to expand.
        hostile = "echo $(cat ~/.ssh/id_ed25519) `id` $HOME 'it''s' \"x\" * ; cmd.exe"
        argv = sandbox.wsl_exec_argv("Debian", ["bash", "-c", hostile])
        self.assertEqual(argv[:6], ["wsl.exe", "-d", "Debian", "--exec", "bash", "-lc"])
        self.assertRegex(argv[6], r'^eval "\$\(echo [A-Za-z0-9+/=]+ \| base64 -d\)"$')
        self.assertEqual(shlex.split(_decoded(argv)), ["bash", "-c", hostile])

    def test_wsl_home_and_windows_drives_are_emptied_and_the_environment_is_fresh(
        self,
    ) -> None:
        script = _decoded(self._argv())
        self.assertIn("'--tmpfs' '/home/u' '--tmpfs' '/mnt'", script)
        self.assertIn(
            "'--clearenv' '--setenv' 'HOME' '/home/u' '--setenv' 'PATH' '/home/u/.local/bin:",
            script,
        )
        self.assertTrue(script.endswith("'bash' '-c' 'ls'"), script[-40:])
        refused = self._argv(home="")
        self.assertIn("cannot find the home directory", refused)

    def test_kept_paths_never_bring_back_home_or_windows_path_entries(self) -> None:
        env = {
            "PATH": "/usr/bin:/home/u/.orca/bin:/home/u:/mnt/c/Windows/System32:.:",
            "SOPHON_SANDBOX_READ": "/mnt/d/data",
        }
        with (
            patch.dict(os.environ, env),
            patch.object(sandbox.sys, "prefix", "/home/u/proj/.venv"),
            patch.object(
                sandbox.sys, "base_prefix", "/home/u/.local/share/uv/python/cp310"
            ),
            patch.object(sandbox.os.path, "realpath", lambda path: path),
        ):
            kept = sandbox._kept_paths("/home/u")
        self.assertEqual(
            kept,
            (
                "/home/u/proj/.venv",
                "/home/u/.local/share/uv/python/cp310",
                "/mnt/d/data",
                "/home/u/.orca/bin",
            ),
        )
        # An interpreter under /tmp or /run is hidden by the fresh tmpfs there, so it is kept too.
        with (
            patch.dict(os.environ, {"PATH": "/usr/bin", "SOPHON_SANDBOX_READ": ""}),
            patch.object(sandbox.sys, "prefix", "/tmp/build/.venv"),
            patch.object(sandbox.sys, "base_prefix", "/usr"),
            patch.object(sandbox.os.path, "realpath", lambda path: path),
        ):
            self.assertEqual(sandbox._kept_paths("/home/u"), ("/tmp/build/.venv",))

    def test_missing_bubblewrap_names_the_distro_and_the_fix(self) -> None:
        workspace = Path(tempfile.mkdtemp())
        with (
            patch.object(sandbox, "_which_bwrap_wsl", return_value=False),
            patch.dict(os.environ, {"SOPHON_WSL_DISTRO": ""}),
        ):
            message = sandbox.windows_confined_argv(
                "ls", workspace=workspace, cwd=workspace, mode="read-only"
            )
        self.assertIn("sandbox unavailable", message)
        self.assertIn("'Debian'", message)


class ConfinedEnvTests(unittest.TestCase):
    def test_drops_dotenv_keys_credentials_and_agent_sockets(self) -> None:
        workspace = Path(tempfile.mkdtemp())
        (workspace / ".env").write_text(
            "PLAIN_NAME=1\nexport OTHER = 2\n# NOT_A_KEY=3\n", encoding="utf-8"
        )
        kept = {
            "PATH": "/usr/bin",
            "HOME": "/h",
            "GIT_AUTHOR_NAME": "me",
            "KEYBOARD": "us",
            "PWD": "/w",
        }
        dropped = {
            "HF_TOKEN": "t", "SOPHON_OPENAI_API_KEY": "k", "AWS_SECRET_ACCESS_KEY": "a", "SSH_AUTH_SOCK": "/s",
            "XAUTHORITY": "/x", "WSL_INTEROP": "/run/WSL/1_interop", "PLAIN_NAME": "1", "OTHER": "2",
        }  # fmt: skip
        with patch.dict(os.environ, {**kept, **dropped}, clear=True):
            env = confined_env(workspace, tmp="/scratch")
        self.assertEqual(set(env), set(kept) | {"TMPDIR", "TMP", "TEMP"})
        self.assertEqual(env["TMPDIR"], "/scratch")


class NetworkAndScopeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.workspace = Path(tempfile.mkdtemp())

    @unittest.skipUnless(landlock.abi_version() >= 4, "needs Landlock ABI 4")
    def test_tcp_is_denied_unless_the_port_is_named(self) -> None:
        server = socket.socket()
        self.addCleanup(server.close)
        server.bind(("127.0.0.1", 0))
        server.listen(2)
        port = server.getsockname()[1]
        probe = [
            sys.executable,
            "-c",
            f"import socket; socket.create_connection(('127.0.0.1', {port}), 3)",
        ]
        base = [
            sys.executable,
            "-I",
            "-S",
            str(_LAUNCHER),
            "--mode",
            "read-only",
            "--workspace",
            str(self.workspace),
        ]
        base += [
            "--read",
            sys.prefix,
        ]  # the probe runs this interpreter, which may live in a venv
        denied = subprocess.run(
            [*base, "--", *probe],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        allowed = subprocess.run(
            [*base, "--connect", str(port), "--", *probe],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        self.assertIn("PermissionError", denied.stderr)
        self.assertEqual(allowed.returncode, 0, allowed.stderr)

    @unittest.skipUnless(landlock.abi_version() >= 6, "needs Landlock ABI 6")
    def test_cannot_signal_a_process_outside(self) -> None:
        victim = subprocess.Popen(["sleep", "30"])
        self.addCleanup(victim.wait)
        self.addCleanup(victim.kill)
        result = _launch(
            "read-only", self.workspace, f"kill -9 {victim.pid}; echo done"
        )
        self.assertIn("done", result.stdout)
        self.assertIsNone(victim.poll())


@unittest.skipUnless(landlock.abi_version() >= 4, "the runner uses Landlock from ABI 4")
class RunnerTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = Path(tempfile.mkdtemp())
        self.workspace = tmp / "ws"
        self.outside = tmp / "outside"
        (self.workspace / "src").mkdir(parents=True)
        self.outside.mkdir()

    def _run(self, mode: str, command: str, timeout_s: float = 30):
        session = ShellSession(cwd=self.workspace)
        session.sandbox_mode = mode
        session.sandbox_workspace = self.workspace
        return session.run(command, timeout_s=timeout_s)

    def test_secrets_do_not_reach_the_command_through_the_environment(self) -> None:
        (self.workspace / ".env").write_text("PLAIN_FROM_DOTENV=1\n", encoding="utf-8")
        leaked = {
            "SOPHON_PROBE_API_KEY": "leak",
            "PLAIN_FROM_DOTENV": "leak",
            "SOPHON_PROBE_PLAIN": "kept",
        }
        with patch.dict(os.environ, leaked):
            result = self._run(
                "read-only",
                'echo "[$SOPHON_PROBE_API_KEY$PLAIN_FROM_DOTENV][$SOPHON_PROBE_PLAIN]"',
            )
        self.assertIn("[][kept]", result.output)

    def test_scratch_directory_is_writable_and_removed(self) -> None:
        result = self._run(
            "read-only", 'echo x > "$TMPDIR/t" && echo "scratch=$TMPDIR"'
        )
        scratch = result.output.strip().rpartition("scratch=")[2]
        self.assertTrue(scratch.startswith(tempfile.gettempdir()), result.output)
        self.assertFalse(Path(scratch).exists())

    def test_timeout_takes_background_children_down(self) -> None:
        result = self._run(
            "workspace-write", "sleep 30 & echo $! > src/pid; wait", timeout_s=1.5
        )
        self.assertEqual(result.exit_code, 124)
        pid = int((self.workspace / "src" / "pid").read_text(encoding="utf-8"))
        for _ in range(20):
            if not Path(f"/proc/{pid}").exists():
                break
            time.sleep(0.1)
        self.assertFalse(Path(f"/proc/{pid}").exists())

    def test_read_only_session_runs_but_cannot_write(self) -> None:
        result = self._run("read-only", "echo x > src/in.txt; echo ran")
        self.assertIn("ran", result.output)
        self.assertFalse((self.workspace / "src" / "in.txt").exists())

    def test_workspace_write_session_writes_inside_only(self) -> None:
        result = self._run(
            "workspace-write", f"echo x > src/in.txt && echo x > {self.outside}/out.txt"
        )
        self.assertNotEqual(result.exit_code, 0)
        self.assertTrue((self.workspace / "src" / "in.txt").exists())
        self.assertFalse((self.outside / "out.txt").exists())


if __name__ == "__main__":
    unittest.main()
