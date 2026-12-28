"""The places where a sandbox profile is connected to the chat loop, the runner and the VM.

Each test fails when its one line of wiring is removed.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from cli import chat
from cli.chat_sandbox import run_vm
from cli.host.windows_deploy import RSYNC_EXCLUDES
from harness.approval import AuthResult
from harness.gate import Harness
from harness.policy import Policy
from harness.tools.registry import ListedTool
from integrations.shell import vm
from integrations.shell.runner import ShellSession

OFFLINE_VM = {
    "backend": "vm",
    "tools": ["shell_*"],
    "net": "none",
    "limits": {"timeout_s": 5},
}


def _row(name: str, origin: str = "builtin") -> ListedTool:
    return ListedTool(
        name, origin, "", {"type": "function", "function": {"name": name}}
    )


class ChatWiringTests(unittest.TestCase):
    def setUp(self) -> None:
        shell_on = mock.patch.dict(os.environ, {"SOPHON_SHELL_TOOLS": "1"})
        shell_on.start()
        self.addCleanup(shell_on.stop)
        self.state = chat._SessionState(processor=None, model=None, meta=None)
        self.state.project_root = str(Path(tempfile.mkdtemp()).resolve())
        policy = Policy(sandbox="offline", sandboxes={"offline": dict(OFFLINE_VM)})
        self.state.harness = Harness(
            project_root=Path(self.state.project_root), policy=policy
        )

    def test_the_model_sees_only_the_tools_its_profile_allows(self) -> None:
        # shell_plug matches shell_* but is injected, which net: none leaves out.
        rows = [_row("shell_exec"), _row("web_search"), _row("shell_plug", "injected")]
        with mock.patch.object(chat, "_listed_tools", return_value=rows):
            tools, _hint = chat._session_tool_bundle(self.state)
        self.assertEqual([tool["function"]["name"] for tool in tools], ["shell_exec"])

    def test_a_shell_tool_runs_with_the_profiles_backend_net_and_limit(self) -> None:
        seen: dict[str, object] = {}

        def execute(session, name, args, **_kwargs):
            seen.update(mode=session.sandbox_mode, backend=session.sandbox_backend)
            seen.update(net=session.sandbox_net, timeout=session.sandbox_timeout_s)
            return "ok"

        call = SimpleNamespace(name="shell_exec", arguments={"command": "ls"})
        with mock.patch("integrations.shell.tools.execute_shell_tool", execute):
            self.assertEqual(chat._execute_one_tool(self.state, call), "ok")
        self.assertEqual(
            seen, {"mode": "vm", "backend": "vm", "net": "none", "timeout": 5}
        )

    def test_an_offline_host_profile_runs_the_shell_in_bubblewrap(self) -> None:
        self.state.harness.policy.sandboxes = {
            "offline": {"workspace": "rw", "net": "none"}
        }
        seen: dict[str, object] = {}

        def execute(session, name, args, **_kwargs):
            seen.update(mode=session.sandbox_mode, backend=session.sandbox_backend)
            return "ok"

        call = SimpleNamespace(name="shell_exec", arguments={"command": "ls"})
        allow = AuthResult.allow("test")  # workspace-write would ask first
        with (
            mock.patch("integrations.shell.tools.execute_shell_tool", execute),
            mock.patch.object(Harness, "authorize", return_value=allow),
        ):
            chat._execute_one_tool(self.state, call)
        self.assertEqual(seen, {"mode": "workspace-write", "backend": "bwrap"})

    def test_the_human_mark_reaches_the_gate(self) -> None:
        seen: list[bool] = []

        def authorize(self, name, args, **kw):
            seen.append(kw.get("human"))
            return AuthResult.deny("stop here")

        for human in (True, False):
            call = SimpleNamespace(
                name="shell_exec", arguments={"command": "ls"}, human=human
            )
            with mock.patch.object(Harness, "authorize", authorize):
                chat._execute_one_tool(self.state, call)
        self.assertEqual(seen, [True, False])

    def test_a_child_inherits_the_session_override_and_bindings(self) -> None:
        from harness.sandbox_profile import Binding
        from harness.subagent.driver import clone_child_session

        parent = self.state.harness
        parent.sandbox_override = "read-only"
        parent.session_bindings.append(Binding("model", "hf:*", "vm"))
        child = clone_child_session(self.state, depth=1, seed=[], agent_type="general")
        self.assertEqual(child.harness.sandbox_override, "read-only")
        self.assertEqual(child.harness.session_bindings, parent.session_bindings)
        self.assertIsNot(child.harness.session_bindings, parent.session_bindings)

    def test_a_typed_shell_command_is_marked_human(self) -> None:
        calls: list[object] = []
        with (
            mock.patch.object(
                chat, "_execute_one_tool", lambda state, call: calls.append(call) or ""
            ),
            mock.patch.object(chat, "_emit"),
        ):
            chat._run_shell_mode_command(self.state, "ls")
        self.assertIs(calls[0].human, True)


class VmToolChatTests(unittest.TestCase):
    """The vm_* tools as the model calls them: chat's executor, the gate, the profile."""

    def setUp(self) -> None:
        shell_on = mock.patch.dict(os.environ, {"SOPHON_SHELL_TOOLS": "1"})
        shell_on.start()
        self.addCleanup(shell_on.stop)
        self.state = chat._SessionState(processor=None, model=None, meta=None)
        self.state.project_root = str(Path(tempfile.mkdtemp()).resolve())
        desk = {**OFFLINE_VM, "tools": ["shell_*", "vm_*"], "vm": "desk"}
        policy = Policy(sandbox="desk", sandboxes={"desk": desk, "host": {}})
        self.state.harness = Harness(
            project_root=Path(self.state.project_root), policy=policy
        )
        self.asked: list[str] = []
        self.runs: list[tuple] = []

    def call(self, name: str, arguments: dict, answer: str = "once") -> str:
        def ask(request) -> str:
            self.asked.append(request.tool)
            return answer

        def desktop(verb, rest="", *, name="", net=""):
            self.runs.append((verb, rest, name, net))
            shot = Path(self.state.project_root) / "shot.png"
            return 0, "done", shot if verb == "screenshot" else None

        call = SimpleNamespace(name=name, arguments=arguments)
        with (
            mock.patch.object(chat, "_ask_permission", ask),
            mock.patch("integrations.shell.vm_tools.vm_desktop", desktop),
        ):
            return chat._execute_one_tool(self.state, call)

    def test_typing_asks_first_and_a_refusal_never_reaches_the_vm(self) -> None:
        self.assertIn("denied", self.call("vm_type", {"text": "ls"}, "deny").lower())
        self.assertEqual((self.asked, self.runs), (["vm_type"], []))
        self.assertEqual(self.call("vm_type", {"text": "ls"}), "done")
        self.assertEqual(self.runs, [("type", "ls", "desk", "none")])

    def test_an_undeclared_argument_is_refused_before_the_user_is_asked(self) -> None:
        padded = {"a": "notes " * 420, "text": "rm -rf ~"}
        self.assertIn("takes no 'a'", self.call("vm_type", padded))
        self.assertEqual((self.asked, self.runs), ([], []))

    def test_the_hint_names_the_guest_and_every_vm_tool(self) -> None:
        from harness import harness_system_hint

        hint = harness_system_hint(self.state.harness)
        self.assertIn("Ubuntu 22.04", hint)
        for tool in ("vm_screenshot", "vm_snapshots", "vm_restore", "vm_reboot"):
            self.assertIn(tool, hint)
        self.state.harness.policy.sandboxes["desk"]["image"] = "debian"
        self.assertIn("Debian 13", harness_system_hint(self.state.harness))

    def test_help_lists_the_vm_verbs(self) -> None:
        help_text = chat._COMMANDS["vm"].help_text
        for verb in ("screenshot", "type", "click", "snapshot", "restore", "forget"):
            self.assertIn(verb, help_text)

    def test_a_screenshot_is_left_for_the_tool_loop_to_attach(self) -> None:
        self.assertIn("done", self.call("vm_screenshot", {}))
        self.assertEqual(self.asked, ["vm_screenshot"])
        self.assertEqual(
            self.state.tool_images,
            [str(Path(self.state.project_root) / "shot.png")],
        )

    def bundle(self) -> tuple[list[str], str]:
        with mock.patch.dict(os.environ, {"SOPHON_SHELL_TOOLS": "1"}):
            tools, hint = chat._session_tool_bundle(self.state)
        return [tool["function"]["name"] for tool in tools], hint or ""

    def test_outside_a_vm_profile_the_tools_are_neither_offered_nor_run(self) -> None:
        names, hint = self.bundle()
        self.assertIn("vm_type", names)
        self.assertIn("vm_screenshot", hint)
        self.state.harness.policy.sandbox = "host"
        names, hint = self.bundle()
        self.assertNotIn("vm_type", names)
        self.assertNotIn("vm_screenshot", hint)
        self.assertTrue(self.call("vm_type", {"text": "ls"}).startswith("error"))
        self.assertEqual((self.asked, self.runs), ([], []))


class HeaderTests(unittest.TestCase):
    def test_a_broken_policy_shows_as_invalid_without_raising(self) -> None:
        from cli.chat_display import _sandbox_name

        root = Path(tempfile.mkdtemp()).resolve()
        for sandboxes in ({"p": {"net": "maybe"}}, {1: "a", "b": "c"}):
            policy = Policy(sandbox="p", sandboxes=sandboxes)
            state = SimpleNamespace(
                harness=Harness(project_root=root, policy=policy),
                project_root=str(root),
            )
            self.assertEqual(_sandbox_name(state), "invalid", sandboxes)


class VmWiringTests(unittest.TestCase):
    def test_the_profiles_network_reaches_the_vm_script(self) -> None:
        session = ShellSession(cwd=Path(tempfile.mkdtemp()))
        session.sandbox_mode, session.sandbox_net = "vm", "none"
        session.sandbox_vm = "desk"
        argvs: list[list[str]] = []

        def popen(argv, *, cwd, timeout_s):
            argvs.append(argv)
            return 0, ""

        with (
            mock.patch.object(vm, "popen_captured", popen),
            mock.patch.object(vm, "_argv", lambda *a, name="": [name, *a]),
        ):
            session.run("true")
            session.run("cd /tmp")
        self.assertEqual([argv[-1] for argv in argvs], ["none", "none"])
        self.assertEqual([argv[0] for argv in argvs], ["desk", "desk"])


class VmCommandTests(unittest.TestCase):
    def _state(self, profile: str) -> SimpleNamespace:
        root = Path(tempfile.mkdtemp())
        (root / ".sophon").mkdir()
        (root / ".sophon" / "harness.yaml").write_text(
            f"sandbox: desk\nsandboxes:\n  desk: {profile}\n", encoding="utf-8"
        )
        return SimpleNamespace(harness=None, project_root=str(root), shell_session=None)

    def test_a_broken_profile_reaches_no_vm(self) -> None:
        # The default VM is not a stand-in for the machine a broken profile may have meant.
        state = self._state("{backend: vm, vm: desk, typo: 1}")
        out: list[str] = []
        with (
            mock.patch.object(vm, "vm_control") as control,
            mock.patch.object(vm, "vm_exec") as run,
        ):
            for verb in ("reset", "up", "exec ls"):
                run_vm(state, verb, out.append)
        control.assert_not_called()
        run.assert_not_called()
        self.assertTrue(all("sandbox unavailable" in line for line in out), out)

    def test_setup_and_reset_build_the_profiles_image(self) -> None:
        state = self._state("{backend: vm, vm: desk, image: debian}")
        for verb in ("setup", "reset"):
            with mock.patch.object(vm, "vm_control", return_value=(0, "")) as control:
                run_vm(state, verb, lambda _line: None)
            self.assertEqual(control.call_args.args, (verb, "--image", "debian"))
            # Either can download a base image: the long limit, not the 90 s of a disk reset.
            self.assertGreaterEqual(control.call_args.kwargs["timeout_s"], 900)
            self.assertEqual(control.call_args.kwargs["name"], "desk")

    def test_desktop_verbs_carry_the_profiles_network_and_never_raise(self) -> None:
        state = self._state("{backend: vm, vm: desk, net: none}")
        out: list[str] = []
        with mock.patch.object(vm, "vm_control", return_value=(0, "pressed esc")) as control:
            run_vm(state, "key esc", out.append)
            run_vm(state, "screenshot ~nouser-sophon-test/x", out.append)
        self.assertEqual(control.call_args.args, ("key", "esc"))
        self.assertEqual((control.call_args.kwargs["name"], control.call_args.kwargs["net"]), ("desk", "none"))
        self.assertEqual(out[0], "pressed esc")
        self.assertTrue(out[1].startswith("error: "), out)
        self.assertEqual(control.call_count, 1)

    def test_a_refused_up_does_not_claim_the_vm_is_booting(self) -> None:
        state = SimpleNamespace(
            harness=None, project_root=tempfile.mkdtemp(), shell_session=None
        )
        for code, booting in ((1, False), (0, True)):
            out: list[str] = []
            with mock.patch.object(vm, "vm_control", return_value=(code, "vm: up")):
                run_vm(state, "up", out.append)
            self.assertEqual(any("booting" in line for line in out), booting, out)


_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "sandbox-vm.sh"


@unittest.skipUnless(shutil.which("bash") and sys.platform != "win32", "needs bash")
class VmScriptTests(unittest.TestCase):
    """sandbox-vm.sh up against a 'running' VM: this process's pid, no QEMU and no ssh."""

    def _up(self, *args: str) -> subprocess.CompletedProcess:
        vm_dir = Path(tempfile.mkdtemp())
        (vm_dir / "disk.qcow2").write_text("")
        (vm_dir / "qemu.pid").write_text(str(os.getpid()))
        (vm_dir / "booted").write_text("2222 none 2048 2\n")
        stubs = Path(tempfile.mkdtemp())
        (stubs / "ssh").write_text("#!/bin/sh\nexit 255\n")
        (stubs / "ssh").chmod(0o755)
        env = {
            **os.environ,
            "SOPHON_VM_DIR": str(vm_dir),
            "PATH": f"{stubs}{os.pathsep}{os.environ['PATH']}",
        }
        return subprocess.run(
            ["bash", str(_SCRIPT), "up", *args],
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )

    def test_up_refuses_other_limits_and_a_missing_value(self) -> None:
        self.assertIn(
            "mem=2048M, wanted 4096M", self._up("--net", "none", "--mem", "4096").stderr
        )
        self.assertIn(
            "cpus=2, wanted 8", self._up("--net", "none", "--cpus", "8").stderr
        )
        self.assertIn("--net needs a value", self._up("--net").stderr)
        self.assertEqual(self._up("--net", "none", "--mem", "2048").returncode, 0)

    def test_up_wait_waits_for_a_running_vm(self) -> None:
        done = self._up("--net", "none", "--wait", "0")
        self.assertIn("ssh not ready after 0s", done.stderr)

    def test_up_refuses_another_display_and_the_images_name(self) -> None:
        self.assertIn(
            "display=, wanted 1", self._up("--net", "none", "--display").stderr
        )
        self.assertEqual(self._up("--net", "none").returncode, 0)
        named = subprocess.run(
            ["bash", str(_SCRIPT), "--name", "images", "status"],
            env={**os.environ, "SOPHON_VM_DIR": tempfile.mkdtemp()},
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        self.assertIn("taken by the base images", named.stderr)


_CURL = """#!/bin/sh
out=""; url=""
while [ $# -gt 0 ]; do
  case "$1" in -o) out="$2"; shift 2 ;; -*) shift ;; *) url="$1"; shift ;; esac
done
case "$url" in *SUMS) cat "$SUMS" ;; *) printf 'image bytes' >"$out" ;; esac
"""


@unittest.skipUnless(shutil.which("bash") and sys.platform != "win32", "needs bash")
class VmImageTests(unittest.TestCase):
    """setup downloads the base image only when it matches the published checksum."""

    def _setup(self, sums: str, **env: str) -> tuple[subprocess.CompletedProcess, Path]:
        home = Path(tempfile.mkdtemp())
        return self._script(
            home, sums, "setup", **env
        ), home / "vm-images" / "ubuntu.img"

    def _script(
        self, home: Path, sums: str, *args: str, **env: str
    ) -> subprocess.CompletedProcess:
        stubs = home / "stubs"
        stubs.mkdir(exist_ok=True)
        for tool in ("qemu-system-x86_64", "qemu-img", "xorriso", "ssh", "ssh-keygen"):
            (stubs / tool).write_text("#!/bin/sh\nexit 0\n")
        (stubs / "curl").write_text(_CURL)
        for stub in stubs.iterdir():
            stub.chmod(0o755)
        (home / "sums").write_text(sums)
        (home / "key.pub").write_text("")
        return subprocess.run(
            ["bash", str(_SCRIPT), *args],
            env={
                **os.environ,
                "HOME": str(home),
                "SOPHON_VM_DIR": str(home / "vm"),
                "SUMS": str(home / "sums"),
                "PATH": f"{stubs}{os.pathsep}{os.environ['PATH']}",
                **env,
            },
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )

    def test_a_matching_image_is_kept(self) -> None:
        digest = hashlib.sha256(b"image bytes").hexdigest()
        done, image = self._setup(f"{digest} *jammy-server-cloudimg-amd64.img\n")
        self.assertTrue(image.is_file(), done.stderr)

    def test_a_corrupted_image_is_dropped(self) -> None:
        done, image = self._setup(f"{'0' * 64} *jammy-server-cloudimg-amd64.img\n")
        self.assertIn("checksum", done.stderr)
        self.assertNotEqual(done.returncode, 0)
        self.assertEqual(list(image.parent.iterdir()), [])

    def test_a_custom_url_needs_a_checksum(self) -> None:
        url = {"SOPHON_VM_IMAGE_URL": "https://example.invalid/my.img"}
        done, image = self._setup("", **url)
        self.assertIn("set SOPHON_VM_IMAGE_SHA256", done.stderr)
        self.assertFalse(image.exists())
        digest = hashlib.sha256(b"image bytes").hexdigest()
        done, image = self._setup("", SOPHON_VM_IMAGE_SHA256=digest, **url)
        self.assertTrue(image.is_file(), done.stderr)

    def test_the_image_is_recorded_with_the_disk_and_reset_can_change_it(self) -> None:
        home = Path(tempfile.mkdtemp())
        debian = hashlib.sha512(b"image bytes").hexdigest()
        sums = f"{debian}  debian-13-generic-amd64.qcow2\n"
        # A first setup with a failed download records nothing, so another image still works.
        failed = self._script(home, "", "setup", "--image", "debian")
        self.assertNotEqual(failed.returncode, 0)
        self.assertFalse((home / "vm" / "image").exists())
        done = self._script(home, sums, "setup", "--image", "debian")
        self.assertEqual(
            (home / "vm" / "image").read_text().strip(), "debian", done.stderr
        )
        (home / "vm" / "disk.qcow2").write_text("")  # qemu-img is a stub
        refused = self._script(home, sums, "setup", "--image", "ubuntu")
        self.assertIn("/vm reset rebuilds it from ubuntu", refused.stderr)
        ubuntu = hashlib.sha256(b"image bytes").hexdigest()
        rebuilt = self._script(
            home,
            f"{ubuntu} *jammy-server-cloudimg-amd64.img\n",
            "reset",
            "--image",
            "ubuntu",
        )
        self.assertIn("rebuilt from ubuntu", rebuilt.stdout, rebuilt.stderr)
        self.assertEqual((home / "vm" / "image").read_text().strip(), "ubuntu")

    def test_the_custom_checksum_is_not_used_for_debian(self) -> None:
        home = Path(tempfile.mkdtemp())
        debian = hashlib.sha512(b"image bytes").hexdigest()
        done = self._script(
            home,
            f"{debian}  debian-13-generic-amd64.qcow2\n",
            "setup",
            "--image",
            "debian",
            SOPHON_VM_IMAGE_URL="https://example.invalid/my.img",
            SOPHON_VM_IMAGE_SHA256="0" * 64,
        )
        self.assertTrue((home / "vm-images" / "debian.img").is_file(), done.stderr)

    def test_reset_keeps_the_image_unless_named_and_the_disk_until_the_new_base_is_there(
        self,
    ) -> None:
        home = Path(tempfile.mkdtemp())
        vm_dir = home / "vm"
        debian = hashlib.sha512(b"image bytes").hexdigest()
        sums = f"{debian}  debian-13-generic-amd64.qcow2\n"
        self._script(home, sums, "setup", "--image", "debian")
        (vm_dir / "disk.qcow2").write_text("old disk")  # qemu-img is a stub
        done = self._script(home, sums, "reset")
        self.assertIn("reset to a clean base image", done.stdout, done.stderr)
        self.assertEqual((vm_dir / "image").read_text().strip(), "debian")
        (vm_dir / "disk.qcow2").write_text("old disk")
        failed = self._script(
            home, "", "reset", "--image", "ubuntu"
        )  # no checksum list
        self.assertNotEqual(failed.returncode, 0)
        self.assertEqual((vm_dir / "disk.qcow2").read_text(), "old disk")
        self.assertEqual((vm_dir / "image").read_text().strip(), "debian")

    def test_an_image_record_without_a_disk_is_not_trusted(self) -> None:
        home = Path(tempfile.mkdtemp())
        (home / "vm").mkdir()
        (home / "vm" / "image").write_text(
            "ubuntu\n"
        )  # left by a disk that was never made
        debian = hashlib.sha512(b"image bytes").hexdigest()
        done = self._script(
            home,
            f"{debian}  debian-13-generic-amd64.qcow2\n",
            "setup",
            "--image",
            "debian",
        )
        self.assertTrue((home / "vm-images" / "debian.img").is_file(), done.stderr)
        self.assertEqual((home / "vm" / "image").read_text().strip(), "debian")

    def test_stray_arguments_are_refused(self) -> None:
        home = Path(tempfile.mkdtemp())
        for args, said in (
            (("reset", "--name", "desk"), "reset: unknown option --name"),
            (("status", "now"), "unexpected now"),
            (("--name",), "--name needs a value"),
            (("--name", "", "status"), "--name needs a value"),
            (("provision", "-x"), "usage: provision RECIPE"),
            (("provision", "desktop", "--name", "desk"), "usage: provision RECIPE"),
            (("wait", "10", "--name"), "usage: wait [SECONDS]"),
            (("wait", "soon"), "usage: wait [SECONDS]"),
            (("exec-b64", "1", "x"), "usage: exec-b64"),
        ):
            done = self._script(home, "", *args)
            self.assertIn(said, done.stderr, args)
            self.assertNotEqual(done.returncode, 0, args)


class DeployTests(unittest.TestCase):
    def test_a_deploy_keeps_the_local_policy(self) -> None:
        # rsync --delete would otherwise wipe grants and bindings that exist only on Windows.
        self.assertIn(".sophon/harness.local.yaml", RSYNC_EXCLUDES)


if __name__ == "__main__":
    unittest.main()
