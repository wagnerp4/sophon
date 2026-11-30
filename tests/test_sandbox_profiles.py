from __future__ import annotations

import shutil
import sys
import tempfile
import unittest
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from types import SimpleNamespace
from unittest import mock

from harness.gate import Harness, ensure_harness
from harness.policy import Policy, load_policy
from harness.sandbox_profile import (
    BUILTINS,
    ProfileError,
    parse_bindings,
    parse_profile,
    parse_profiles,
    resolve,
)
from harness.subagent.driver import clone_child_session


class ProfileTests(unittest.TestCase):
    def test_builtins_keep_the_old_mode_names(self) -> None:
        self.assertEqual(
            {name: p.mode for name, p in BUILTINS.items()},
            {name: name for name in BUILTINS},
        )
        ranks = [
            BUILTINS[name].rank
            for name in ("full", "workspace-write", "read-only", "vm")
        ]
        self.assertEqual(ranks, sorted(ranks))

    def test_parse_maps_backend_and_workspace_to_a_mode(self) -> None:
        self.assertEqual(parse_profile("Reader", {}).mode, "read-only")
        writer = parse_profile("writer", {"backend": "bwrap", "workspace": "rw"})
        self.assertEqual(
            (writer.name, writer.backend, writer.mode),
            ("writer", "bwrap", "workspace-write"),
        )
        self.assertEqual(parse_profile("box", {"backend": "vm"}).mode, "vm")

    def test_invalid_profiles_are_rejected_with_a_reason(self) -> None:
        bad = {
            "read-only": {},
            "x": {"backend": "docker"},
            "y": {"workspace": "none"},
            "z": {"backend": "vm", "workspace": "rw"},
            "w": {"net": "engine"},
            "u": {"net": "lan"},
            "s": {"tools": "shell_*"},
            "v": ["not", "a", "mapping"],
        }
        for name, data in bad.items():
            with self.assertRaises(ProfileError, msg=name):
                parse_profile(name, data)

    def test_tool_allow_list_and_net(self) -> None:
        offline = parse_profile("offline", {"net": "none"})
        self.assertTrue(offline.allows_tool("zotero_search"))
        self.assertFalse(offline.allows_tool("web_search"))
        self.assertFalse(offline.allows_tool("github_create"))
        shell_only = parse_profile(
            "shell", {"tools": ["shell_*", "editor_read"], "net": "none"}
        )
        self.assertTrue(shell_only.allows_tool("shell_exec"))
        self.assertTrue(shell_only.allows_tool("editor_read"))
        self.assertFalse(shell_only.allows_tool("editor_propose_edit"))
        self.assertTrue(
            all(profile.allows_tool("web_search") for profile in BUILTINS.values())
        )

    def test_limits(self) -> None:
        box = parse_profile(
            "box",
            {
                "backend": "vm",
                "net": "none",
                "limits": {"mem_mb": 4096, "cpus": 4, "timeout_s": 120},
            },
        )
        self.assertEqual((box.mem_mb, box.cpus, box.timeout_s), (4096, 4, 120))
        self.assertEqual(
            parse_profile("fast", {"limits": {"timeout_s": 10}}).timeout_s, 10
        )
        for limits in (
            {"mem_mb": 4096},
            {"timeout_s": 0},
            {"timeout_s": "10"},
            {"gpu": 1},
            ["timeout_s"],
        ):
            with self.assertRaises(ProfileError, msg=str(limits)):
                parse_profile("x", {"limits": limits})

    def test_vm_boot_arguments_follow_the_profile(self) -> None:
        from integrations.shell.vm import vm_up_args

        box = parse_profile(
            "box",
            {"backend": "vm", "net": "none", "limits": {"mem_mb": 4096, "cpus": 4}},
        )
        self.assertEqual(
            vm_up_args(box),
            ["--net", "none", "--mem", "4096", "--cpus", "4", "--image", "ubuntu"],
        )
        self.assertEqual(
            vm_up_args(BUILTINS["vm"]), ["--net", "full", "--image", "ubuntu"]
        )
        self.assertEqual(vm_up_args(None), [])

    def test_desktop_machine_keys(self) -> None:
        from integrations.shell import vm

        desk = parse_profile(
            "desktop",
            {
                "backend": "vm",
                "vm": "desk",
                "image": "debian",
                "display": True,
                "limits": {"disk_gb": 30},
            },
        )
        self.assertEqual(
            (desk.vm, desk.image, desk.display, desk.disk_gb),
            ("desk", "debian", True, 30),
        )
        self.assertEqual(
            vm.vm_up_args(desk),
            ["--net", "full", "--disk", "30G", "--image", "debian", "--display"],
        )
        self.assertEqual(vm.vm_name(desk), "desk")
        self.assertEqual(vm.vm_name(BUILTINS["vm"]), "")
        self.assertEqual(vm.vm_name(BUILTINS["read-only"]), "")
        self.assertEqual(
            vm._argv("status", name="desk")[-3:], ["--name", "desk", "status"]
        )
        self.assertNotIn("--name", vm._argv("status"))
        bad = (
            {"vm": "desk"},
            {"backend": "vm", "vm": "Desk One"},
            {"backend": "vm", "image": "arch"},
            {"backend": "vm", "display": "yes"},
            {"limits": {"disk_gb": 30}},
        )
        for data in bad:
            with self.assertRaises(ProfileError, msg=str(data)):
                parse_profile("x", data)

    @unittest.skipIf(
        sys.platform == "win32" or shutil.which("bash") is None, "needs bash"
    )
    def test_provision_checks_the_recipe_before_touching_a_vm(self) -> None:
        from integrations.shell.vm import vm_control

        expected = {
            "../x": "usage: provision RECIPE",
            "nope": "no recipe 'nope'",
            "desktop": "VM is not running",
        }
        for recipe, message in expected.items():
            code, output = vm_control(
                "provision", recipe, name="unit-test-absent", timeout_s=30
            )
            self.assertEqual(code, 1, output)
            self.assertIn(message, output)
        self.assertFalse(
            (Path.home() / ".local/share/sophon/vm-unit-test-absent").exists()
        )

    def test_allow_list_profiles(self) -> None:
        from integrations.shell.vm import _b64, vm_up_args

        web = parse_profile(
            "web",
            {
                "backend": "vm",
                "net": "allowlist",
                "allow": ["Deb.Debian.org", "*.debian.org"],
            },
        )
        self.assertEqual(
            (web.net, web.allow), ("allowlist", ("deb.debian.org", "*.debian.org"))
        )
        self.assertEqual(
            vm_up_args(web),
            [
                "--net",
                "allowlist",
                "--allow-b64",
                _b64("deb.debian.org,*.debian.org"),
                "--image",
                "ubuntu",
            ],
        )
        # Network tools run on the host, where the VM's list does not hold them: they go, as with none.
        self.assertFalse(web.allows_tool("web_search"))
        self.assertTrue(web.allows_tool("shell_exec"))
        bad = (
            {"backend": "vm", "net": "allowlist"},
            {"backend": "vm", "net": "allowlist", "allow": []},
            {"backend": "vm", "net": "allowlist", "allow": ["https://deb.debian.org/"]},
            {"backend": "vm", "net": "allowlist", "allow": "deb.debian.org"},
            {"backend": "bwrap", "net": "allowlist", "allow": ["deb.debian.org"]},
            {"backend": "vm", "net": "full", "allow": ["deb.debian.org"]},
            {"backend": "vm", "net": "proxy"},
        )
        for data in bad:
            with self.assertRaises(ProfileError, msg=str(data)):
                parse_profile("x", data)

    def test_credential_routes(self) -> None:
        from integrations.shell.vm import _b64, vm_up_args

        data = {
            "backend": "vm",
            "net": "allowlist",
            "allow": ["github.com", "*.example.org"],
            "credentials": [
                {"host": "GitHub.com", "env": "GITHUB_TOKEN", "scheme": "basic"},
                {
                    "host": "api.example.org",
                    "env": "EXAMPLE_KEY",
                    "header": "x-api-key",
                },
            ],
        }
        keyed = parse_profile("keyed", data)
        self.assertEqual(
            keyed.credentials[0],
            ("github.com", "Authorization", "basic", "x-access-token", "GITHUB_TOKEN"),
        )
        self.assertEqual(
            keyed.credentials[1],
            ("api.example.org", "x-api-key", "raw", "", "EXAMPLE_KEY"),
        )
        routes = "github.com\tAuthorization\tbasic\tx-access-token\tGITHUB_TOKEN\napi.example.org\tx-api-key\traw\t\tEXAMPLE_KEY\n"
        self.assertEqual(keyed.net_spec, "github.com,*.example.org\n" + routes)
        args = vm_up_args(keyed)
        self.assertEqual(args[args.index("--routes-b64") + 1], _b64(routes))
        self.assertIn(
            "--env-file-b64", args
        )  # where the values are; the values themselves never travel
        plain = parse_profile(
            "plain", {"backend": "vm", "net": "allowlist", "allow": ["github.com"]}
        )
        self.assertEqual(
            (plain.net_spec, parse_profile("off", {"backend": "vm"}).net_spec),
            ("github.com", ""),
        )
        self.assertNotIn("--routes-b64", vm_up_args(plain))
        bad = (
            [{"host": "evil.org", "env": "X"}],  # not on the allow list
            [{"host": "*.example.org", "env": "X"}],  # a credential names one host
            [{"host": "github.com"}],
            [{"host": "github.com", "env": "A"}, {"host": "github.com", "env": "B"}],
            [{"host": "github.com", "env": "X", "scheme": "digest"}],
            [
                {"host": "github.com", "env": "X", "value": "s3cret"}
            ],  # the value belongs in .env
            "github.com",
        )
        for credentials in bad:
            with self.assertRaises(ProfileError, msg=str(credentials)):
                parse_profile("x", {**data, "credentials": credentials})
        with self.assertRaises(ProfileError):
            parse_profile(
                "x",
                {"backend": "vm", "net": "full", "credentials": data["credentials"]},
            )

    def test_a_vm_command_carries_the_profiles_network(self) -> None:
        from integrations.shell import vm
        from integrations.shell.runner import ShellSession

        session = ShellSession(cwd=Path.cwd())
        session.sandbox_net, session.sandbox_vm, session.sandbox_allow = (
            "allowlist",
            "desk",
            "a.example,*.b.example",
        )
        self.assertEqual(
            session._vm_target(),
            {"net": "allowlist", "name": "desk", "allow": "a.example,*.b.example"},
        )
        seen: list[list[str]] = []
        with mock.patch.object(
            vm, "popen_captured", lambda argv, **_kw: (seen.append(argv), (0, ""))[1]
        ):
            vm.vm_exec("true", **session._vm_target())
            vm.vm_exec("true", net="none")
        self.assertEqual(seen[0][-2:], ["allowlist", vm._b64("a.example,*.b.example")])
        self.assertEqual(seen[1][-1], "none")

    @unittest.skipIf(
        sys.platform == "win32"
        or shutil.which("bash") is None
        or shutil.which("git") is None,
        "needs bash and git",
    )
    def test_a_push_into_a_vm_leaves_secrets_and_ignored_files_behind(self) -> None:
        import subprocess

        from integrations.shell.landlock import is_hidden_name
        from integrations.shell.vm import _script_path

        names = (
            ".env",
            ".env.local",
            ".env.example",
            "sub/.env",
            "sub/.env.prod.template",
            "sub/b.py",
            "a b.txt",
            "build/out.o",
        )
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for name in (*names, ".git/config", "node_modules/x/i.js"):
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_text("x", encoding="utf-8")

            def listed() -> set[str]:
                out = subprocess.run(
                    ["bash", str(_script_path()), "push-list", str(root)],
                    capture_output=True,
                    text=True,
                    timeout=30,
                    check=False,
                )
                return {
                    line.removeprefix("./") for line in out.stdout.splitlines() if line
                }

            visible = {
                name for name in names if not is_hidden_name(name.rsplit("/", 1)[-1])
            }
            self.assertEqual(
                listed(), visible
            )  # a plain folder: everything but secrets, .git and node_modules
            (root / ".git" / "config").unlink()
            (root / ".git").rmdir()
            subprocess.run(["git", "init", "-q", str(root)], check=True, timeout=30)
            (root / ".gitignore").write_text(
                "build/\nnode_modules/\n", encoding="utf-8"
            )
            self.assertEqual(
                listed(), (visible - {"build/out.o"}) | {".gitignore"}
            )  # a checkout: what git would track

    def test_parse_profiles_keeps_errors_instead_of_dropping_them(self) -> None:
        profiles, errors = parse_profiles(
            {"scratch": {"backend": "vm"}, "broken": {"backend": "docker"}}
        )
        self.assertIn("scratch", profiles)
        self.assertIn("full", profiles)
        self.assertNotIn("broken", profiles)
        self.assertIn("backend must be one of", errors["broken"])


class BindingTests(unittest.TestCase):
    def test_parse_and_match(self) -> None:
        rows = [
            {"model": "hf:*", "sandbox": "Scratch", "lock": True},
            {"agent": "research", "sandbox": "read_only"},
            {"model": "x", "agent": "y", "sandbox": "vm"},
            {"model": "lmstudio:*"},
            "nope",
        ]
        bindings, errors = parse_bindings(rows)
        self.assertEqual(
            [(b.kind, b.sandbox, b.lock) for b in bindings],
            [("model", "scratch", True), ("agent", "read-only", False)],
        )
        self.assertEqual(len(errors), 3)
        self.assertTrue(bindings[0].matches("hf:gemma4_12b_it", ""))
        self.assertTrue(bindings[0].matches("HF:Gemma", ""))
        self.assertFalse(bindings[0].matches("lmstudio:hf-model", ""))
        self.assertTrue(bindings[1].matches("hf:x", "research"))
        self.assertFalse(bindings[1].matches("research", ""))


class PolicyFileTests(unittest.TestCase):
    def test_profiles_and_bindings_load_and_local_bindings_come_first(self) -> None:
        root = Path(tempfile.mkdtemp())
        (root / ".sophon").mkdir()
        (root / ".sophon" / "harness.yaml").write_text(
            "sandbox: scratch\nsandboxes:\n  scratch: {backend: vm}\nassign:\n  - {model: 'hf:*', sandbox: read-only}\n",
            encoding="utf-8",
        )
        (root / ".sophon" / "harness.local.yaml").write_text(
            "sandboxes:\n  scratch: {backend: bwrap, workspace: rw}\nassign:\n  - {model: 'hf:gemma*', sandbox: scratch}\n",
            encoding="utf-8",
        )
        policy = load_policy(root)
        self.assertEqual(policy.sandbox, "scratch")
        self.assertEqual(
            policy.sandboxes["scratch"], {"backend": "bwrap", "workspace": "rw"}
        )
        self.assertEqual([row["model"] for row in policy.assign], ["hf:gemma*", "hf:*"])

    def test_unknown_sandbox_name_is_kept_not_turned_into_full(self) -> None:
        root = Path(tempfile.mkdtemp())
        (root / ".sophon").mkdir()
        (root / ".sophon" / "harness.yaml").write_text(
            "sandbox: typo-box\n", encoding="utf-8"
        )
        self.assertEqual(load_policy(root).sandbox, "typo-box")


PROFILES = {
    "scratch": {"backend": "bwrap", "workspace": "rw"},
    "broken": {"backend": "docker"},
    "offline": {"tools": ["shell_*", "vault_*", "web_search"], "net": "none"},
}
ASSIGN = [
    {"model": "hf:*", "sandbox": "read-only", "lock": True},
    {"model": "lmstudio:qwen*", "sandbox": "scratch"},
    {"model": "ollama:*", "sandbox": "broken"},
    {"agent": "research", "sandbox": "workspace-write"},
]


def _state(
    backend: str = "lmstudio", model: str = "qwen3.8-27b", **extra: object
) -> SimpleNamespace:
    harness = Harness(
        project_root=Path(tempfile.mkdtemp()),
        policy=Policy(
            sandbox="workspace-write", sandboxes=dict(PROFILES), assign=list(ASSIGN)
        ),
    )
    return SimpleNamespace(
        harness=harness,
        backend_id=backend,
        server_model=model,
        preset_key=None,
        model_path="",
        **extra,
    )


class ResolveFunctionTests(unittest.TestCase):
    def test_order_lock_override_binding_default_and_floor(self) -> None:
        bindings, _ = parse_bindings(ASSIGN)

        def name(
            route: str, override: str | None = None, floor=None, agent: str = ""
        ) -> str:
            got = resolve(default="workspace-write", raw_profiles=PROFILES, bindings=bindings, override=override,
                          route=route, agent_type=agent, floor=floor)  # fmt: skip
            return got.profile.name if got.profile else got.error

        self.assertEqual(name("hf:x", override="full"), "read-only")
        self.assertEqual(name("lmstudio:qwen3", override="vm"), "vm")
        self.assertEqual(name("lmstudio:qwen3"), "scratch")
        self.assertEqual(name("lmstudio:gemma"), "workspace-write")
        self.assertIn("backend must be one of", name("ollama:llama3"))
        self.assertEqual(name("lmstudio:gemma", floor=BUILTINS["vm"]), "vm")
        self.assertEqual(
            name("lmstudio:gemma", agent="research", floor=BUILTINS["full"]),
            "workspace-write",
        )


class ResolutionTests(unittest.TestCase):
    def test_binding_follows_the_model_route(self) -> None:
        state = _state()
        self.assertEqual(ensure_harness(state).sandbox_profile.name, "scratch")
        state.server_model = "gemma-4-12b"
        self.assertEqual(ensure_harness(state).sandbox_profile.name, "workspace-write")
        state.backend_id, state.preset_key = "hf", "gemma4_12b_it"
        harness = ensure_harness(state)
        self.assertEqual(harness.route, "hf:gemma4_12b_it")
        self.assertEqual(harness.sandbox, "read-only")

    def test_session_override_beats_a_binding_but_not_a_lock(self) -> None:
        state = _state()
        harness = ensure_harness(state)
        harness.set_sandbox("vm")
        self.assertEqual(harness.sandbox, "vm")
        state.backend_id, state.preset_key = "hf", "llama2_7b_chat"
        self.assertEqual(ensure_harness(state).sandbox, "read-only")
        with self.assertRaises(ValueError):
            harness.set_sandbox("full")
        with self.assertRaises(ValueError):
            _state().harness.set_sandbox("no-such-profile")

    def test_human_commands_skip_the_prompt_only_inside_a_confined_profile(
        self,
    ) -> None:
        asked: list[str] = []
        harness = ensure_harness(_state(model="gemma-4-12b"))
        harness.policy.deny.append("shell_exec(curl *)")

        def ask(request) -> str:
            asked.append(request.summary)
            return "deny"

        cwd = harness.project_root
        self.assertTrue(
            harness.authorize(
                "shell_exec", {"command": "make"}, cwd=cwd, ask=ask, human=True
            ).allowed
        )
        self.assertFalse(
            harness.authorize(
                "shell_exec", {"command": "curl x"}, cwd=cwd, ask=ask, human=True
            ).allowed
        )
        self.assertFalse(
            harness.authorize(
                "shell_exec", {"command": "make"}, cwd=cwd, ask=ask
            ).allowed
        )
        harness.set_sandbox("full")
        self.assertFalse(
            harness.authorize(
                "shell_exec", {"command": "make"}, cwd=cwd, ask=ask, human=True
            ).allowed
        )
        self.assertEqual(asked, ["make", "make"])

    def test_broken_profile_fails_closed(self) -> None:
        state = _state(backend="ollama", model="llama3")
        harness = ensure_harness(state)
        self.assertEqual(harness.sandbox, "invalid")
        for tool, args in (
            ("shell_exec", {"command": "ls"}),
            ("vault_read", {"path": "a.md"}),
        ):
            verdict = harness.authorize(tool, args, cwd=harness.project_root, ask=None)
            self.assertFalse(verdict.allowed)
            self.assertIn("backend must be one of", verdict.message)

    def test_profile_filters_the_schema_and_denies_at_execute(self) -> None:
        from harness.tools.registry import ListedTool

        harness = ensure_harness(_state(model="gemma-4-12b"))
        harness.set_sandbox("offline")
        rows = [ListedTool(name, origin, "x", {}) for name, origin in (
            ("shell_exec", "nexus"), ("vault_read", "mcp"), ("web_search", "nexus"),
            ("editor_propose_edit", "nexus"), ("lms_plugin", "injected"),
        )]  # fmt: skip
        self.assertEqual(
            [row.name for row in harness.filter_schema(rows)],
            ["shell_exec", "vault_read"],
        )
        verdict = harness.authorize(
            "editor_propose_edit", {}, cwd=harness.project_root, ask=None
        )
        self.assertEqual(
            (verdict.allowed, verdict.message),
            (
                False,
                "error: permission denied (sandbox profile offline does not allow editor_propose_edit)",
            ),
        )
        self.assertFalse(
            harness.authorize(
                "web_search", {"query": "x"}, cwd=harness.project_root, ask=None
            ).allowed
        )
        self.assertTrue(
            harness.authorize(
                "vault_read", {"path": "a.md"}, cwd=harness.project_root, ask=None
            ).allowed
        )

    def test_child_agent_binding_cannot_loosen_the_parent(self) -> None:
        parent = _state(model="gemma-4-12b")
        ensure_harness(parent).set_sandbox("read-only")
        parent.harness.sandbox_override = None
        parent.harness.policy.sandbox = "read-only"
        child = ensure_harness(
            clone_child_session(parent, depth=1, seed=[], agent_type="research")
        )
        self.assertEqual(child.sandbox, "read-only")
        self.assertIn("raised to parent read-only", child.resolve_sandbox().source)
        loose = _state(model="gemma-4-12b", subagent_agent_type="")
        ensure_harness(loose).policy.sandbox = "full"
        relaxed = ensure_harness(
            clone_child_session(loose, depth=1, seed=[], agent_type="research")
        )
        self.assertEqual(
            (relaxed.sandbox, relaxed.resolve_sandbox().source),
            ("workspace-write", "binding agent=research"),
        )


if __name__ == "__main__":
    unittest.main()
