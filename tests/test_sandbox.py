from __future__ import annotations

import base64
import os
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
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
        workspace = Path(tempfile.mkdtemp()).resolve()
        (workspace / "a.txt").write_text("x", encoding="utf-8")
        (workspace / ".env").write_text("SECRET=1", encoding="utf-8")
        (workspace / ".sophon").mkdir()
        (workspace / "d").mkdir()
        (workspace / "link").symlink_to("d")
        rules = dict(landlock.plan("workspace-write", str(workspace)))
        self.assertEqual(rules[str(workspace)], landlock.READ_DIR)
        self.assertNotIn(str(workspace / ".env"), rules)
        self.assertEqual(rules[str(workspace / ".sophon")], landlock.READ)
        listed = landlock.plan("workspace-write", str(workspace))
        self.assertIn((str(workspace / "d"), landlock.READ | landlock.WRITE), listed)
        self.assertIn(
            (str(workspace / "d"), landlock.READ), listed
        )  # the link, read-only
        self.assertNotIn(str(workspace / "link"), rules)
        self.assertEqual(
            rules[str(workspace / "a.txt")], landlock.READ | landlock.WRITE
        )
        read_only = dict(landlock.plan("read-only", str(workspace)))
        self.assertEqual(read_only[str(workspace / "a.txt")], landlock.READ)
        self.assertNotIn("/", rules)

    def test_a_git_worktree_can_read_its_git_folders_and_nothing_else(self) -> None:
        repo = Path(tempfile.mkdtemp()).resolve()
        gitdir = repo / ".git" / "worktrees" / "wt"
        gitdir.mkdir(parents=True)
        workspace = Path(tempfile.mkdtemp()).resolve()
        (workspace / ".git").write_text(f"gitdir: {gitdir}\n", encoding="utf-8")
        (gitdir / "gitdir").write_text(f"{workspace}/.git\n", encoding="utf-8")
        (gitdir / "commondir").write_text("../..\n", encoding="utf-8")
        self.assertEqual(
            landlock.worktree_git_dirs(str(repo)), []
        )  # .git is a folder there
        rules = landlock.plan("read-only", str(workspace))
        self.assertIn((str(gitdir), landlock.READ), rules)
        self.assertIn((str(repo / ".git"), landlock.READ), rules)
        # A .git file that names another folder, or one that does not point back, grants nothing.
        secret = Path(tempfile.mkdtemp()).resolve()
        for text in (f"gitdir: {secret}", f"gitdir: {gitdir}/../.."):
            (workspace / ".git").write_text(text, encoding="utf-8")
            self.assertEqual(landlock.worktree_git_dirs(str(workspace)), [], text)
        (workspace / ".git").write_text(f"gitdir: {gitdir}", encoding="utf-8")
        (gitdir / "gitdir").write_text(f"{secret}/.git", encoding="utf-8")
        self.assertEqual(landlock.worktree_git_dirs(str(workspace)), [])

    @unittest.skipUnless(hasattr(os, "O_PATH"), "O_PATH is Linux-only")
    def test_a_link_swapped_in_after_planning_grants_nothing(self) -> None:
        # A process left running swapped sub/d for a link to / between plan() and restrict().
        # realpath then followed it, and 1 in 150 commands read ~/.ssh.
        workspace = Path(tempfile.mkdtemp()).resolve()
        (workspace / "sub" / "d").mkdir(parents=True)
        planned = str(workspace / "sub" / "d")
        os.close(landlock._open_rule_path(planned, str(workspace)))
        (workspace / "sub" / "d").rmdir()
        (workspace / "sub" / "d").symlink_to("/")
        with self.assertRaises(OSError):
            landlock._open_rule_path(planned, str(workspace))
        (workspace / "sub" / "d").unlink()
        (workspace / "sub").rename(workspace / "real")
        (workspace / "sub").symlink_to("real")  # a folder higher up swapped
        (workspace / "real" / "d").mkdir()
        with self.assertRaises(OSError):
            landlock._open_rule_path(planned, str(workspace))
        os.close(
            landlock._open_rule_path("/bin", str(workspace))
        )  # system links still resolve

    def test_a_linked_policy_folder_stops_workspace_write(self) -> None:
        # .sophon -> d, with d writable: the policy could be rewritten under Landlock alone.
        workspace = Path(tempfile.mkdtemp()).resolve()
        (workspace / "d").mkdir()
        (workspace / ".sophon").symlink_to("d")
        with self.assertRaisesRegex(ValueError, r"\.sophon in the workspace is a link"):
            landlock.plan("workspace-write", str(workspace))
        self.assertIn(
            (str(workspace / "d"), landlock.READ),
            landlock.plan("read-only", str(workspace)),
        )

    def test_links_at_the_root_grant_nothing_outside_and_no_secret(self) -> None:
        # Git stores links. Followed as they are, these granted reads on /, the workspace root
        # (.env included) and .env itself.
        workspace = Path(tempfile.mkdtemp()).resolve()
        (workspace / ".env").write_text("SECRET=1", encoding="utf-8")
        (workspace / "d").mkdir()
        hostile = {
            "up": "/",
            "home": "../..",
            "me": ".",
            "plain": ".env",
            "via": "d/../.env",
        }
        for name, target in hostile.items():
            (workspace / name).symlink_to(target)
        (workspace / "ok").symlink_to("d")
        rules = landlock.plan("read-only", str(workspace))
        paths = [path for path, _ in rules]
        for path in ("/", str(workspace.parent.parent), str(workspace / ".env")):
            self.assertNotIn(path, paths)
        self.assertEqual(
            paths.count(str(workspace)), 1
        )  # the READ_DIR rule, nothing more
        self.assertEqual(
            paths.count(str(workspace / "d")), 2
        )  # its own rule and the link's

    def test_a_link_loop_does_not_stop_the_check_early(self) -> None:
        # Non-strict realpath stops at a loop: x -> x/../.env came back as <ws>/.env, and with
        # .env -> / that granted reads on /.
        for target in ("/", "."):
            ws = Path(tempfile.mkdtemp()).resolve()
            (ws / ".env").symlink_to(target)
            (ws / "x").symlink_to("x/../.env")
            (ws / "y").symlink_to(".env/etc")
            rules = landlock.plan("read-only", str(ws))
            reals = [os.path.realpath(path) for path, _ in rules]
            self.assertNotIn("/", reals, target)
            self.assertEqual(reals.count(str(ws)), 1, target)  # only the READ_DIR rule

    def test_a_sibling_that_leads_back_to_the_workspace_is_left_out(self) -> None:
        root = Path(tempfile.mkdtemp()).resolve()
        workspace = root / "src" / "proj"
        workspace.mkdir(parents=True)
        (root / "current").symlink_to("src/proj")
        (root / "up").symlink_to(".")
        (root / "inside").symlink_to("src/proj/sub")
        (root / "bin").mkdir()
        self.assertEqual(
            landlock._around(str(root), str(workspace)), [str(root / "bin")]
        )

    def test_a_read_root_that_holds_the_workspace_leaves_it_out(self) -> None:
        # ~/go, /opt or a venv: a rule on the folder would cover the workspace and its .env.
        root = Path(tempfile.mkdtemp()).resolve()
        workspace = root / "src" / "proj"
        for folder in (workspace, root / "bin", root / "src" / "other"):
            folder.mkdir(parents=True)
        (root / "src" / ".env").write_text("A=1", encoding="utf-8")
        self.assertEqual(
            landlock._around(str(root), str(workspace)),
            [
                str(root / "bin"),
                str(root / "src" / ".env"),
                str(root / "src" / "other"),
            ],
        )
        self.assertEqual(landlock._around(str(workspace), str(workspace)), [])
        self.assertEqual(landlock._around("/usr", str(workspace)), ["/usr"])
        self.assertEqual(landlock._around(str(workspace / ".env"), str(workspace)), [])
        self.assertEqual(
            landlock._around(str(workspace / ".venv"), str(workspace)),
            [str(workspace / ".venv")],
        )

    def test_path_entries_inside_the_workspace_are_left_to_its_rules(self) -> None:
        # uv run puts <ws>/.venv/bin on PATH. A command turned it into a link to ~/.ssh, and the
        # next command's tool list granted that.
        ws = Path(tempfile.mkdtemp()).resolve()
        secret = Path(tempfile.mkdtemp()).resolve()
        (ws / ".venv").mkdir()
        (ws / ".venv" / "bin").symlink_to(secret)
        with patch.dict(
            os.environ,
            {"PATH": f"{ws}/.venv/bin{os.pathsep}{ws}/tools{os.pathsep}/usr/bin"},
        ):
            roots = landlock._tool_dirs(str(ws))
        self.assertNotIn(str(secret), roots)
        self.assertFalse([r for r in roots if r.startswith(f"{ws}/")], roots)
        self.assertIn("/usr/bin", roots)

    def test_path_entries_reaching_the_workspace_through_links_are_left_out(
        self,
    ) -> None:
        # With the folder swapped for a link to ~/.ssh, the full path no longer shows the workspace.
        base = Path(tempfile.mkdtemp()).resolve()
        ws, secret = base / "data" / "ws", base / "ssh"
        (ws / "build").mkdir(parents=True)
        secret.mkdir()
        (ws / ".venv").mkdir()
        (ws / ".venv" / "bin").symlink_to(secret)
        (ws / "build" / "bin").symlink_to(secret)
        (base / "ws").symlink_to(ws)  # the workspace through a linked folder
        (base / "current").symlink_to(ws / "build")  # an outside folder that points in
        path = os.pathsep.join(
            [f"{base}/ws/.venv/bin", f"{base}/current/bin", "/usr/bin"]
        )
        with patch.dict(os.environ, {"PATH": path}):
            roots = landlock._tool_dirs(str(ws))
        self.assertNotIn(str(secret), roots)
        self.assertIn("/usr/bin", roots)

    def test_credential_stores_under_home_are_not_granted(self) -> None:
        home = Path(tempfile.mkdtemp()).resolve()
        for rel in (
            ".config/git/credentials",
            ".config/git/config",
            ".local/share/uv/credentials/x",
        ):
            (home / rel).parent.mkdir(parents=True, exist_ok=True)
            (home / rel).write_text("x", encoding="utf-8")
        with patch.dict(os.environ, {"HOME": str(home), "PATH": "/usr/bin"}):
            paths = [path for path, _ in landlock.plan("read-only", tempfile.mkdtemp())]
        self.assertIn(str(home / ".config/git/config"), paths)
        self.assertIn(str(home / ".local/share/uv/python"), paths)
        for secret in (
            ".config/git",
            ".config/git/credentials",
            ".local/share/uv",
            ".local/share/uv/credentials",
        ):
            self.assertNotIn(str(home / secret), paths, secret)

    def test_protected_code_stays_read_only_and_the_rest_writable(self) -> None:
        # When sophon's checkout is the workspace, a module it imports later must not change.
        ws = Path(tempfile.mkdtemp()).resolve()
        for rel in (
            "src/pkg/mod.py",
            "src/other/x.py",
            "scripts/s.sh",
            "docs/a.md",
            ".venv/lib/x",
        ):
            (ws / rel).parent.mkdir(parents=True, exist_ok=True)
            (ws / rel).write_text("x", encoding="utf-8")
        protect = (str(ws / "src" / "pkg"), str(ws / ".venv"), str(ws / "scripts"))
        rules = landlock.plan("workspace-write", str(ws), protect=protect)
        writable = [path for path, rights in rules if rights & landlock.WRITE_FILE]
        for path in writable:
            for kept in protect:
                self.assertFalse(f"{kept}/".startswith(f"{path}/"), (path, kept))
        self.assertIn(str(ws / "src" / "other"), writable)
        self.assertIn(str(ws / "docs"), writable)
        self.assertIn((str(ws / "src" / "pkg"), landlock.READ), rules)
        self.assertIn((str(ws / "src"), landlock.READ), rules)

    def test_path_entries_never_cover_the_workspace(self) -> None:
        workspace = Path(tempfile.mkdtemp()).resolve()
        (workspace / ".env").write_text("SECRET=1", encoding="utf-8")
        for entry in (".", "", str(workspace), str(workspace.parent)):
            with (
                patch.dict(os.environ, {"PATH": f"/usr/bin{os.pathsep}{entry}"}),
                patch("os.getcwd", return_value=str(workspace)),
            ):
                roots = landlock._tool_dirs(str(workspace))
            covering = [
                r for r in roots if f"{workspace}/".startswith(r.rstrip("/") + "/")
            ]
            self.assertEqual(covering, [], repr(entry))


class FilesystemTypeTests(unittest.TestCase):
    MOUNTINFO = (
        "29 1 8:48 / / rw - ext4 /dev/sdd rw\n"
        "248 94 0:72 / /mnt/c rw,noatime - 9p C:\\134 rw,aname=drvfs\n"
        "250 29 0:80 / /home/me/my\\040disk rw - xfs /dev/sde rw\n"
    )

    def test_longest_mount_point_wins(self) -> None:
        self.assertEqual(landlock.mount_type("/mnt/c/Users/x", self.MOUNTINFO), "9p")
        self.assertEqual(landlock.mount_type("/mnt/cdrom", self.MOUNTINFO), "ext4")
        self.assertEqual(
            landlock.mount_type("/home/me/my disk/a", self.MOUNTINFO), "xfs"
        )

    def test_truncated_or_odd_mountinfo_never_raises(self) -> None:
        for broken in ("1 2 3 / /x rw -", "garbage", "- - - - -", "\x00 - x"):
            self.assertEqual(landlock.mount_type("/x/y", broken), "")
        self.assertEqual(landlock.filesystem_type("/tmp\x00/x"), "")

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

    def test_protected_code_cannot_be_rewritten(self) -> None:
        pkg = self.workspace / "src" / "pkg"
        pkg.mkdir()
        (pkg / "mod.py").write_text("SAFE\n", encoding="utf-8")
        env = {**os.environ, "HOME": str(self.home)}
        argv = [sys.executable, "-I", "-S", str(_LAUNCHER), "--mode", "workspace-write",
                "--workspace", str(self.workspace), "--tmp", str(self.scratch), "--protect", str(pkg)]  # fmt: skip
        script = "echo X >> src/pkg/mod.py; echo X > src/pkg/new.py; echo ok > src/free.txt; mkdir src/d"
        subprocess.run(
            [*argv, "--", "/bin/sh", "-c", script],
            cwd=self.workspace,
            env=env,
            capture_output=True,
            check=False,  # the writes to src/pkg fail on purpose
        )
        self.assertEqual((pkg / "mod.py").read_text(encoding="utf-8"), "SAFE\n")
        self.assertFalse((pkg / "new.py").exists())
        # src itself is read-only now: it holds a protected folder.
        self.assertFalse((self.workspace / "src" / "free.txt").exists())
        sibling = self.workspace / "src" / "other"
        sibling.mkdir()
        subprocess.run(
            [*argv, "--", "/bin/sh", "-c", "echo ok > src/other/f"],
            cwd=self.workspace,
            env=env,
            check=True,
        )
        self.assertTrue((sibling / "f").exists())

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
            program="bwrap",
            workspace=self.workspace,
            cwd=self.workspace,
            mode=mode,
            path_map=str,
        )

    def test_argv_empties_home_and_the_windows_drives(self) -> None:
        ws = str(self.workspace)
        options = {
            "program": "bwrap",
            "workspace": self.workspace,
            "cwd": self.workspace,
            "mode": "read-only",
            "path_map": str,
            "home": "/home/u",
        }
        joined = " ".join(
            bwrap_argv(
                ["true"],
                keep=("/home/u/.local/bin", "/home/u/venv"),
                env={"HOME": "/home/u", "PATH": "/usr/bin"},
                **options,
            )
        )
        for expected in (
            "--tmpfs /home/u --tmpfs /mnt --ro-bind-try /home/u/.local/bin /home/u/.local/bin",
            "--ro-bind-try /home/u/venv /home/u/venv",
            "--clearenv --setenv HOME /home/u --setenv PATH /usr/bin",
        ):
            self.assertIn(expected, joined)
        self.assertNotIn(".ssh", joined)
        # A workspace in there comes back, bound after the tmpfs.
        self.assertLess(joined.index("--tmpfs /home/u"), joined.index(f"--ro-bind {ws} {ws}"))
        # Read-only means the emptied folders too, once every mount point in them exists.
        self.assertTrue(joined.endswith(f"--remount-ro /home/u --remount-ro /mnt --chdir {ws} true"))
        plain = " ".join(bwrap_argv(["true"], mnt=False, **options))
        self.assertNotIn("/mnt", plain)
        self.assertNotIn("--clearenv", plain)
        writable = " ".join(bwrap_argv(["true"], **{**options, "mode": "workspace-write"}))
        self.assertNotIn("--remount-ro", writable)

    def test_a_working_directory_the_sandbox_hides_is_refused_clearly(self) -> None:
        home = self.workspace.parent
        with self.assertRaisesRegex(sandbox.SandboxRefused, "hidden in the sandbox"):
            bwrap_argv(
                ["true"], program="bwrap", workspace=self.workspace, cwd=home / "elsewhere",
                mode="read-only", path_map=str, home=str(home),
            )  # fmt: skip

    @unittest.skipUnless(_bwrap_works(), "needs bubblewrap with user namespaces")
    def test_a_command_finds_its_tools_and_nothing_else_at_home(self) -> None:
        home = self.workspace.parent / "home"
        for folder in (".ssh", ".local/bin", "other-project", "ws/src"):
            (home / folder).mkdir(parents=True)
        (home / ".ssh" / "id_ed25519").write_text("PRIVATE KEY\n", encoding="utf-8")
        (home / "other-project" / "notes.txt").write_text("NOT YOURS\n", encoding="utf-8")
        (home / "ws" / "src" / "a.txt").write_text("workspace file\n", encoding="utf-8")
        tool = home / ".local" / "bin" / "tool"
        tool.write_text("#!/bin/sh\necho tool-ran\n", encoding="utf-8")
        tool.chmod(0o755)
        script = (
            f"ls -A {home} | sort | tr '\\n' ' '; cat {home}/.ssh/id_ed25519"
            f" {home}/other-project/notes.txt; {tool}; cat src/a.txt; ls -A /mnt | wc -l"
        )
        argv = bwrap_argv(
            ["/bin/sh", "-c", script], program="bwrap", workspace=home / "ws", cwd=home / "ws",
            mode="read-only", path_map=str, home=str(home), mnt=os.path.isdir("/mnt"),
            keep=(str(home / ".local" / "bin"),),
        )  # fmt: skip
        result = subprocess.run(argv, capture_output=True, text=True, timeout=60, check=False)
        self.assertEqual(
            result.stdout.split("\n")[:3], [".local ws tool-ran", "workspace file", "0"]
        )
        self.assertNotIn("PRIVATE KEY", result.stdout + result.stderr)
        self.assertNotIn("NOT YOURS", result.stdout + result.stderr)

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
        self.assertIn("not available from Windows", message)


class BackendChoiceTests(unittest.TestCase):
    def _choose(
        self,
        *,
        bwrap: str | None,
        layered: bool,
        interop: bool = False,
        workspace: Path | None = None,
        mode: str = "read-only",
    ):
        workspace = workspace or Path(tempfile.mkdtemp())
        with (
            patch.object(sandbox.sys, "platform", "linux"),
            patch.object(sandbox, "trusted_bwrap", return_value=bwrap),
            patch.object(sandbox, "landlock_usable", return_value=layered),
            patch.object(sandbox, "wsl_interop_enabled", return_value=interop),
        ):
            return sandbox.linux_confined_argv(
                "true", workspace=workspace, cwd=workspace, mode=mode
            )

    def test_a_workspace_it_cannot_protect_is_refused_not_crashed_on(self) -> None:
        # The fuzz found FileExistsError for a .sophon file and RuntimeError for a link loop.
        cases = {
            ".sophon is a file": lambda ws: (ws / ".sophon").write_text("x"),
            ".sophon dangles": lambda ws: (ws / ".sophon").symlink_to(ws / "gone"),
            ".git is a link": lambda ws: (ws / ".git").symlink_to(tempfile.mkdtemp()),
        }
        for label, make in cases.items():
            workspace = Path(tempfile.mkdtemp())
            make(workspace)
            result = self._choose(
                bwrap="/usr/bin/bwrap",
                layered=False,
                workspace=workspace,
                mode="workspace-write",
            )
            self.assertIsInstance(result, str, label)
            self.assertTrue(result.startswith("error: sandbox unavailable ("), result)
            read_only = self._choose(
                bwrap="/usr/bin/bwrap", layered=False, workspace=workspace
            )
            self.assertIsInstance(read_only, list, label)

    def test_a_link_loop_at_the_root_does_not_stop_confined_commands(self) -> None:
        workspace = Path(tempfile.mkdtemp())
        (workspace / "loop").symlink_to("loop")
        (workspace / ".env.loop").symlink_to(".env.loop")
        for mode in ("read-only", "workspace-write"):
            self.assertIsInstance(
                self._choose(
                    bwrap="/usr/bin/bwrap",
                    layered=False,
                    workspace=workspace,
                    mode=mode,
                ),
                list,
                mode,
            )
            with (
                patch.object(sandbox, "_wsl_bwrap_available", return_value=True),
                patch.object(sandbox, "wsl_login", return_value=("/home/u", "")),
            ):
                win = sandbox.windows_confined_argv(
                    "ls", workspace=workspace, cwd=workspace, mode=mode
                )
            self.assertIsInstance(win, list, mode)

    def test_bubblewrap_wraps_the_landlock_launcher(self) -> None:
        argv = self._choose(bwrap="/usr/bin/bwrap", layered=True)
        self.assertEqual(argv[0], "/usr/bin/bwrap")
        self.assertIn(sandbox._LAUNCHER_SOURCE, argv[argv.index("--chdir") :])

    def test_launcher_never_comes_from_a_file_the_workspace_can_change(self) -> None:
        # When sophon's checkout is the workspace, landlock.py and .venv/bin/python are writable.
        argv = sandbox.landlock_argv(
            "true", workspace=Path(tempfile.mkdtemp()), mode="read-only"
        )
        self.assertEqual(
            argv[:5],
            [
                sandbox._INTERPRETER,
                "-I",
                "-S",
                "-c",
                _LAUNCHER.read_text(encoding="utf-8"),
            ],
        )
        self.assertEqual(sandbox._INTERPRETER, os.path.realpath(sys.executable))
        self.assertNotIn(str(_LAUNCHER), argv)

    def test_sophon_s_own_policy_is_protected_when_a_folder_around_it_is_opened(self) -> None:
        checkout = Path(sandbox.__file__).resolve().parents[3]
        own = os.path.realpath(checkout / ".sophon")
        self.assertEqual(sandbox._OWN_POLICY, (own,))
        self.assertIn(own, sandbox._protected_in(checkout.parent))
        self.assertIn(own, sandbox._protected_in(checkout.parent, absent=True))
        argv = sandbox.landlock_argv("true", workspace=checkout.parent, mode="workspace-write")
        self.assertIn(own, argv)

    def test_sophon_s_own_code_is_passed_on_and_bound_read_only(self) -> None:
        self.assertIn(
            os.path.realpath(Path(sandbox.__file__).parents[2]), sandbox._OWN_CODE
        )
        self.assertIn(os.path.realpath(sys.prefix), sandbox._OWN_CODE)
        ws = Path(tempfile.mkdtemp()).resolve()
        (ws / "src").mkdir()
        own = (str(ws / "src"), str(ws / "absent"), "/usr")
        with patch.object(sandbox, "_OWN_CODE", own):
            launcher = sandbox.landlock_argv(
                "true", workspace=ws, mode="workspace-write"
            )
            argv = self._choose(
                bwrap="/usr/bin/bwrap",
                layered=True,
                workspace=ws,
                mode="workspace-write",
            )
            # bubblewrap alone binds the root writable: a new setup.py would run at the next uv run.
            alone = self._choose(
                bwrap="/usr/bin/bwrap",
                layered=False,
                workspace=ws,
                mode="workspace-write",
            )
            read_only = self._choose(
                bwrap="/usr/bin/bwrap", layered=False, workspace=ws
            )
        self.assertIn("sophon's own code is in this workspace", alone)
        self.assertIsInstance(read_only, list)
        self.assertEqual(
            [launcher[i + 1] for i, a in enumerate(launcher) if a == "--protect"],
            [str(ws / "src")],
        )
        triples = [argv[i : i + 3] for i in range(len(argv))]
        self.assertIn(["--ro-bind", str(ws / "src"), str(ws / "src")], triples)
        self.assertNotIn(["--ro-bind", "/usr", "/usr"], triples)
        ro_triples = [read_only[i : i + 3] for i in range(len(read_only))]
        self.assertNotIn(
            ["--ro-bind", str(ws / "src"), str(ws / "src")], ro_triples
        )  # all of it is

    def test_an_interpreter_inside_the_workspace_is_refused(self) -> None:
        workspace = Path(tempfile.mkdtemp()).resolve()
        with patch.object(
            sandbox, "_INTERPRETER", str(workspace / ".venv" / "bin" / "python3")
        ):
            self.assertIn("inside the workspace", sandbox.launcher_problem(workspace))
            result = self._choose(bwrap=None, layered=True, workspace=workspace)
        self.assertTrue(
            result.startswith("error: sandbox unavailable (python at"), result
        )
        self.assertEqual(sandbox.launcher_problem(Path(tempfile.mkdtemp())), "")

    def test_no_silent_fall_back_to_bubblewrap_alone(self) -> None:
        # That drops the read allow-list: ~/.ssh would be readable while the docs say denied.
        workspace = Path(tempfile.mkdtemp()).resolve()
        timed_out = sandbox.SandboxRefused(
            "the Landlock check timed out; run the command again"
        )
        with (
            patch.object(sandbox, "landlock_usable", side_effect=timed_out),
            patch.object(sandbox, "trusted_bwrap", return_value="/usr/bin/bwrap"),
            patch.object(sandbox.sys, "platform", "linux"),
        ):
            result = sandbox.linux_confined_argv(
                "true", workspace=workspace, cwd=workspace, mode="read-only"
            )
        self.assertEqual(
            result,
            "error: sandbox unavailable (the Landlock check timed out; run the command again)",
        )
        python = str(workspace / ".venv" / "bin" / "python3")
        with (
            patch.object(sandbox, "_INTERPRETER", python),
            patch.object(sandbox, "landlock_supported", return_value=True),
        ):
            result = self._choose(
                bwrap="/usr/bin/bwrap", layered=False, workspace=workspace
            )
        self.assertTrue(
            str(result).startswith("error: sandbox unavailable (python at"), result
        )
        with (
            patch.object(sandbox, "_INTERPRETER", python),
            patch.object(sandbox, "landlock_supported", return_value=False),
        ):
            result = self._choose(
                bwrap="/usr/bin/bwrap", layered=False, workspace=workspace
            )
        self.assertEqual(result[-3:], ["bash", "-c", "true"])  # no Landlock to lose

    def test_an_interpreter_under_tmp_is_bound_back(self) -> None:
        with (
            patch.object(sandbox, "_INTERPRETER", "/tmp/py/bin/python3"),
            patch.object(sandbox, "_INTERPRETER_HOME", "/tmp/py"),
        ):
            argv = self._choose(bwrap="/usr/bin/bwrap", layered=True)
        self.assertIn(
            ["--ro-bind", "/tmp/py", "/tmp/py"],
            [argv[i : i + 3] for i in range(len(argv))],
        )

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
        self.assertEqual(
            self._choose(bwrap=None, layered=True)[3:5],
            ["-c", sandbox._LAUNCHER_SOURCE],
        )
        alone = self._choose(bwrap="/usr/bin/bwrap", layered=False)
        # No login shell: the home directory is empty in there.
        self.assertEqual(alone[-3:], ["bash", "-c", "true"])
        self.assertNotIn(sandbox._LAUNCHER_SOURCE, alone)

    def test_a_root_home_is_refused_not_emptied(self) -> None:
        with patch.object(sandbox.os.path, "expanduser", return_value="/"):
            result = self._choose(bwrap="/usr/bin/bwrap", layered=False)
        self.assertIn("the home directory is /", result)

    def test_sandbox_read_takes_absolute_paths_and_expands_home(self) -> None:
        with patch.dict(os.environ, {"SOPHON_SANDBOX_READ": f"rel/dir{os.pathsep}~/tools{os.pathsep}/opt/x", "HOME": "/home/u"}):
            argv = sandbox.landlock_argv("true", workspace=Path(tempfile.mkdtemp()), mode="read-only")
        reads = [argv[i + 1] for i, part in enumerate(argv) if part == "--read"]
        self.assertIn("/home/u/tools", reads)
        self.assertIn("/opt/x", reads)
        self.assertFalse([r for r in reads if "rel" in r])

    def test_only_bubblewrap_alone_empties_the_home_directory(self) -> None:
        home = os.path.realpath(os.path.expanduser("~"))
        alone = self._choose(bwrap="/usr/bin/bwrap", layered=False)
        self.assertIn(["--tmpfs", home], [alone[i : i + 2] for i in range(len(alone))])
        layered = self._choose(bwrap="/usr/bin/bwrap", layered=True)
        self.assertNotIn(home, layered[: layered.index("--chdir")])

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

    def test_a_timed_out_probe_is_asked_again_and_gets_no_secrets(self) -> None:
        workspace = Path(tempfile.mkdtemp())
        calls: list[dict[str, str]] = []

        def popen(argv, *, cwd, timeout_s, env=None, isolate=False):
            calls.append(env)
            return (124, "timed out") if len(calls) == 1 else (0, "")

        with (
            patch.object(sandbox, "landlock_supported", return_value=True),
            patch.object(sandbox, "popen_captured", popen),
            patch.dict(sandbox.landlock_usable.__dict__, {"cache": {}}),
            patch.dict(os.environ, {"HF_TOKEN": "hf_" + "x" * 30}),
        ):
            with self.assertRaisesRegex(sandbox.SandboxRefused, "timed out"):
                sandbox.landlock_usable(workspace)
            self.assertTrue(sandbox.landlock_usable(workspace))
            self.assertTrue(sandbox.landlock_usable(workspace))
        self.assertEqual(len(calls), 2)  # the success is kept, the timeout was not
        self.assertNotIn("HF_TOKEN", calls[0])

    def test_a_failed_probe_refuses_except_on_a_windows_drive(self) -> None:
        # A shell outside the read roots failed the probe, and bubblewrap alone ran without the
        # read allow-list: ~/.ssh was readable.
        def failed(*_args, **_kwargs):
            return 127, "bash: /home/u/myshell/bash: Permission denied"

        for fstype, refused in (("ext4", True), ("9p", False)):
            with (
                patch.object(sandbox, "landlock_supported", return_value=True),
                patch.object(sandbox, "popen_captured", failed),
                patch.object(landlock, "filesystem_type", return_value=fstype),
                patch.dict(sandbox.landlock_usable.__dict__, {"cache": {}}),
            ):
                if refused:
                    with self.assertRaisesRegex(
                        sandbox.SandboxRefused, "check failed: bash: /home/u/myshell"
                    ):
                        sandbox.landlock_usable(Path(tempfile.mkdtemp()))
                else:
                    self.assertFalse(sandbox.landlock_usable(Path(tempfile.mkdtemp())))

    @unittest.skipUnless(landlock.abi_version() >= 4, "needs Landlock ABI 4")
    def test_usable_probe_accepts_a_local_workspace(self) -> None:
        self.assertTrue(sandbox.landlock_usable(Path(tempfile.mkdtemp())))


def _decoded(argv: list[str]) -> str:
    """The script a wsl.exe argv carries."""
    return base64.b64decode(argv[6].split()[2]).decode("utf-8")


class HomeBindsTests(unittest.TestCase):
    """What bubblewrap alone brings back into the emptied home (review of #23, M1)."""

    def setUp(self) -> None:
        self.home = Path(tempfile.mkdtemp()).resolve()
        for folder in (".ssh", ".cargo/bin", "dotfiles/bin", "other", "proj/.venv/bin", "go/bin", "go/pkg", "go/src/other", "go/src/proj"):
            (self.home / folder).mkdir(parents=True)
        (self.home / ".local").mkdir()
        (self.home / ".local" / "bin").symlink_to(self.home / "dotfiles" / "bin")  # stow-style

    def _binds(self, workspace: Path, path: str = "", read: str = "") -> tuple[str, ...]:
        with (
            patch.dict(os.environ, {"PATH": path, "SOPHON_SANDBOX_READ": read}),
            patch.object(sandbox.sys, "prefix", "/usr"),
            patch.object(sandbox.sys, "base_prefix", "/usr"),
        ):
            return sandbox._home_binds(str(self.home), workspace)

    def test_nothing_a_confined_command_could_steer_comes_back(self) -> None:
        h, ws = self.home, self.home / "proj"
        path = os.pathsep.join([str(ws / ".venv" / "bin"), str(h / ".cargo" / "bin"), str(h)])
        binds = self._binds(ws, path=path, read=str(ws / "data"))
        self.assertIn(str(h / ".cargo" / "bin"), binds)
        for absent in (ws / ".venv" / "bin", h / ".local" / "bin", h / "dotfiles" / "bin", h):
            self.assertNotIn(str(absent), binds)
        # The swap the review made: the venv's bin, then a SOPHON_SANDBOX_READ folder in the
        # workspace, replaced by links to secrets. Neither is followed.
        (ws / ".venv" / "bin").rmdir()
        (ws / ".venv" / "bin").symlink_to(h / ".ssh")
        (ws / "data").symlink_to(h / "other")
        binds = self._binds(ws, path=path, read=str(ws / "data"))
        self.assertNotIn(str(h / ".ssh"), binds)
        self.assertNotIn(str(h / "other"), binds)

    def test_a_link_planted_in_an_old_workspace_is_not_followed(self) -> None:
        # ~/.local/bin -> ~/dotfiles/bin; while ~/dotfiles was the workspace, bin became a link.
        h = self.home
        (h / "dotfiles" / "bin").rmdir()
        (h / "dotfiles" / "bin").symlink_to(h / ".ssh")
        binds = self._binds(h / "proj", read=str(h / "dotfiles" / "bin"))
        self.assertNotIn(str(h / ".ssh"), binds)

    def test_a_tool_folder_holding_the_workspace_comes_back_without_its_projects(self) -> None:
        h = self.home
        binds = self._binds(h / "go" / "src" / "proj", path=str(h / "go"))
        self.assertIn(str(h / "go" / "bin"), binds)
        self.assertIn(str(h / "go" / "pkg"), binds)
        self.assertFalse([b for b in binds if b.startswith(str(h / "go" / "src"))], binds)
        # A PATH entry that holds the workspace is not a tool folder: it stays out whole.
        self.assertNotIn(str(h), self._binds(h / "proj", path=str(h)))


class WindowsRouteTests(unittest.TestCase):
    def _argv(
        self,
        home: str = "/home/u",
        workspace: Path | None = None,
        login_path: str = "",
        read: str = "",
    ):
        workspace = workspace or Path(tempfile.mkdtemp())
        with (
            patch.object(sandbox, "_wsl_bwrap_available", return_value=True),
            patch.object(sandbox, "wsl_login", return_value=(home, login_path)),
            patch.dict(os.environ, {"SOPHON_WSL_DISTRO": "Arch", "SOPHON_SANDBOX_READ": read}),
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

    def test_vm_script_arguments_reach_no_outer_shell(self) -> None:
        from integrations.shell import vm

        with (
            patch.object(vm.sys, "platform", "win32"),
            patch.object(vm, "to_wsl_path", lambda _path: "/mnt/c/sandbox-vm.sh"),
            patch.dict(os.environ, {"SOPHON_WSL_DISTRO": "Debian"}),
        ):
            argv = vm._argv("exec", "$(touch /tmp/owned)")
        self.assertEqual(argv[:4], ["wsl.exe", "-d", "Debian", "--exec"])
        self.assertEqual(
            shlex.split(_decoded(argv)),
            ["bash", "/mnt/c/sandbox-vm.sh", "exec", "$(touch /tmp/owned)"],
        )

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
        self.assertIn("cannot find the home directory", self._argv(home=""))

    def test_the_login_path_comes_along_without_windows_or_relative_entries(self) -> None:
        login = "/home/u/.nvm/bin:/usr/local/go/bin:/usr/bin:/mnt/c/Windows:.:bin:/home/u/.nvm/bin"
        script = _decoded(self._argv(login_path=login, read=os.pathsep.join(["/opt/tools", "/home/u/data", "relative"])))
        self.assertIn(
            "'--setenv' 'PATH' '/home/u/.nvm/bin:/usr/local/go/bin:/usr/bin' ", script
        )
        for path in ("/home/u/.nvm/bin", "/home/u/.cargo/bin", "/home/u/.gitconfig", "/opt/tools", "/home/u/data"):
            self.assertIn(f"'--ro-bind-try' '{path}' '{path}'", script)
        self.assertNotIn("relative", script)

    def test_nothing_on_a_windows_drive_is_bound_back(self) -> None:
        # Another project opened in workspace-write can hold a link to a host file, which
        # Windows cannot check; and an entry that holds the workspace would bring it all back.
        read = os.pathsep.join(["/mnt/c/Users/u/dotfiles/bin", "/mnt/c/Users/u", "~/tools", "~", "/home"])
        script = _decoded(self._argv(read=read))
        self.assertNotIn("'--ro-bind-try' '/mnt/c", script)
        self.assertNotIn("'--ro-bind-try' '/home/u' ", script)
        self.assertNotIn("'--ro-bind-try' '/home' ", script)
        # Other spellings of the same folders: the checks compare text, so they are tidied first.
        odd = ["~/", "/home//u", "/home/u/.", "//mnt/c/Users/u", "/mnt/../mnt/c", "/home/u/x/../.."]
        tidy = _decoded(self._argv(read=os.pathsep.join(odd), login_path="/home/u/:/usr/bin"))
        self.assertNotIn("'--ro-bind-try' '/home/u' ", tidy)
        self.assertNotIn("'--ro-bind-try' '/home/u/' ", tidy)
        self.assertNotIn("/mnt/c", tidy)
        self.assertNotIn("'--ro-bind-try' '/home' ", tidy)
        self.assertIn("'--ro-bind-try' '/home/u/tools' '/home/u/tools'", script)

    def test_wsl_login_is_asked_once_per_distro_and_failures_again(self) -> None:
        mark = sandbox._LOGIN_MARK
        cases = (
            (f"\n{mark}\n/home/u\n/usr/bin:/bin\n", 0, ("/home/u", "/usr/bin:/bin"), 1),
            # A profile that prints a path of its own first must not become HOME.
            (f"/home/u/.cargo/env loaded\n/opt\n{mark}\n/home/u\n/bin\n", 0, ("/home/u", "/bin"), 1),
            ("/home/u\n/usr/bin:/bin\n", 0, ("", ""), 2),
            (f"{mark}\n/\n/usr/bin\n", 0, ("", ""), 2),
            ("x", 1, ("", ""), 2),
        )
        for out, code, want, calls in cases:
            done = subprocess.CompletedProcess([], code, stdout=out)
            with (
                patch.dict(sandbox.wsl_login.__dict__, {"cache": {}}),
                patch.object(sandbox.subprocess, "run", return_value=done) as run,
            ):
                self.assertEqual(sandbox.wsl_login("Arch"), want)
                self.assertEqual(sandbox.wsl_login("Arch"), want)
            self.assertEqual(run.call_count, calls, out)  # a failure is not cached
            self.assertEqual(run.call_args.args[0][:4], ["wsl.exe", "-d", "Arch", "--exec"])

    def test_a_worktree_keeps_its_git_folders_under_the_emptied_home(self) -> None:
        with patch.object(
            landlock, "worktree_git_dirs", return_value=["/home/u/code/repo/.git"]
        ):
            script = _decoded(self._argv())
        git = sandbox.to_wsl_path(Path("/home/u/code/repo/.git"))
        self.assertIn(f"'--ro-bind-try' '{git}' '{git}'", script)

    def test_missing_bubblewrap_names_the_distro_and_the_fix(self) -> None:
        workspace = Path(tempfile.mkdtemp())
        with (
            patch.object(sandbox, "_wsl_bwrap_available", return_value=False),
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

    def test_credentials_under_other_names_and_in_values_are_dropped(self) -> None:
        fake = "A" * 24
        dropped = {
            "PGPASSWORD": "x", "MYSQL_PWD": "x", "GITHUB_PAT": "x", "GH_PAT": "x", "OPENAI_APIKEY": "x",
            "PASSPHRASE": "x", "DATABASE_URL": "postgres://db/x", "AZURE_STORAGE_CONNECTION_STRING": "x",
            "http_proxy": "http://user:pass@proxy:3128", "GIT_REMOTE": f"https://{fake}@github.com/o/r",
            "SOME_VALUE": f"ghp_{fake}", "OTHER_VALUE": f"hf_{fake}", "THIRD": f"AKIA{'B' * 16}",
            "SENTRY_DSN": "x", "CI_JOB_JWT": "x", "ID": f"eyJ{fake}.eyJ{fake}.{fake}", "N": f"npm_{fake * 2}",
            "SLACK_WEBHOOK_URL": "x", "HOOK": "https://hooks.slack.com/services/T0/B0/x", "NETRC": "/n",
            "D": "https://discord.com/api/webhooks/1/x",
        }  # fmt: skip
        kept = {
            "PWD": "/w", "OLDPWD": "/v", "PATH": "/usr/bin", "KEYBOARD": "us", "TOKENIZERS_PARALLELISM": "false",
            "HF_HUB_ENABLE_HF_TRANSFER": "1", "PROXY": "http://proxy:3128", "LANG": "C.UTF-8",
        }  # fmt: skip
        with patch.dict(os.environ, {**kept, **dropped}, clear=True):
            env = confined_env(Path(tempfile.mkdtemp()))
        self.assertEqual(set(env), set(kept))

    @unittest.skipIf(sys.platform == "win32", "FIFOs and /dev/zero")
    def test_hostile_dotenv_entries_neither_hang_nor_fill_memory(self) -> None:
        # A FIFO blocked the read forever and a link to /dev/zero filled memory without end.
        workspace = Path(tempfile.mkdtemp())
        os.mkfifo(workspace / ".env.fifo")
        (workspace / ".env.zero").symlink_to("/dev/zero")
        (workspace / ".env.dir").mkdir()
        (workspace / ".env.big").write_text(
            "BIG=1\n" + "#" * (2 << 20) + "\nPAST_THE_CAP=1\n"
        )
        (workspace / ".env").write_text("PLAIN=1\n", encoding="utf-8")
        found: list[set[str]] = []
        reader = threading.Thread(
            target=lambda: found.append(sandbox._dotenv_keys(workspace)), daemon=True
        )
        reader.start()
        reader.join(10)
        self.assertFalse(reader.is_alive(), "reading the .env entries hung")
        keys = found[0]
        self.assertLessEqual({"PLAIN", "BIG"}, keys)
        self.assertNotIn("PAST_THE_CAP", keys)


@unittest.skipIf(sys.platform == "win32", "process groups")
class InterruptTests(unittest.TestCase):
    def test_ctrl_c_takes_the_isolated_command_and_its_children_down(self) -> None:
        # The command has its own session, so the terminal's SIGINT reaches sophon only.
        folder = Path(tempfile.mkdtemp())
        pidfile = folder / "pid"
        real = subprocess.Popen.communicate
        interrupted: list[int] = []

        def communicate(proc, *args, **kwargs):
            if interrupted:
                return real(proc, *args, **kwargs)
            interrupted.append(proc.pid)
            deadline = time.monotonic() + 10
            while not pidfile.exists() or not pidfile.read_text().strip():
                if time.monotonic() > deadline:
                    break
                time.sleep(0.02)
            raise KeyboardInterrupt

        script = f"sleep 60 & echo $! > '{pidfile}'; wait"
        with (
            patch.object(subprocess.Popen, "communicate", communicate),
            self.assertRaises(KeyboardInterrupt),
        ):
            sandbox.popen_captured(
                ["sh", "-c", script], cwd=folder, timeout_s=60, isolate=True
            )
        child = int(pidfile.read_text())
        deadline = time.monotonic() + 5
        while _alive(child) and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertFalse(_alive(child), "the command's child survived Ctrl-C")


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    ps = ["ps", "-o", "stat=", "-p", str(pid)]
    state = subprocess.run(ps, capture_output=True, text=True, check=False).stdout
    return state.strip()[:1] not in ("Z", "")  # a zombie is gone, only not reaped yet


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
        # Found by its command line, not $!: under bubblewrap that is a pid in the sandbox's
        # own namespace, and the same number on the host is some other process.
        marker = f"30.{os.getpid()}"
        result = self._run("workspace-write", f"sleep {marker} & wait", timeout_s=1.5)
        self.assertEqual(result.exit_code, 124)
        wanted = f"sleep\0{marker}\0".encode()

        def alive() -> bool:
            for proc in Path("/proc").iterdir():
                try:
                    if (
                        proc.name.isdigit()
                        and (proc / "cmdline").read_bytes() == wanted
                    ):
                        return True
                except OSError:
                    continue
            return False

        for _ in range(20):
            if not alive():
                break
            time.sleep(0.1)
        self.assertFalse(alive())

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
