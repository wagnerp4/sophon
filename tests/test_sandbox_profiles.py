from __future__ import annotations

import os
import shutil
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from types import SimpleNamespace

from harness.gate import Harness, ensure_harness
from harness.policy import Policy, load_policy
from harness.sandbox_profile import (
    BUILTINS,
    ProfileError,
    canonical_name,
    combine,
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

    def test_net_none_runs_the_shell_in_bubblewrap(self) -> None:
        # Round 3, N2: backend landlock with net: none kept UDP and local sockets.
        with self.assertRaisesRegex(ProfileError, "needs bubblewrap"):
            parse_profile("p", {"backend": "landlock", "net": "none"})
        offline = parse_profile("p", {"workspace": "rw", "net": False})
        self.assertEqual((offline.backend, offline.shell_backend), ("auto", "bwrap"))
        self.assertEqual(parse_profile("p", {"workspace": "rw"}).shell_backend, "auto")
        self.assertEqual(
            parse_profile("p", {"backend": "vm", "net": "none"}).shell_backend, "vm"
        )
        # A child on Landlock alone held to an offline parent gets bubblewrap too.
        ll = parse_profile("ll", {"backend": "landlock"})
        self.assertEqual(combine(ll, offline).shell_backend, "bwrap")

    def test_seatbelt_is_a_confined_host_backend(self) -> None:
        box = parse_profile("box", {"backend": "seatbelt", "workspace": "rw"})
        self.assertEqual((box.mode, box.shell_backend), ("workspace-write", "seatbelt"))
        offline = parse_profile("off", {"backend": "seatbelt", "net": "none"})
        self.assertEqual(
            (offline.mode, offline.shell_backend), ("read-only", "seatbelt")
        )
        for other in ("auto", "bwrap", "landlock"):
            child = parse_profile("c", {"backend": other})
            self.assertEqual(combine(child, box).backend, "seatbelt", other)
            self.assertEqual(combine(box, child).backend, "seatbelt", other)
        vm = parse_profile("desk", {"backend": "vm"})
        self.assertEqual(combine(box, vm).backend, "vm")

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
            {"backend": "vm", "vm": "images"},
            {"backend": "vm", "vm": ""},
            {"backend": "vm", "vm": 7},
            {"backend": "vm", "image": "arch"},
            {"backend": "vm", "display": "yes"},
            {"limits": {"disk_gb": 30}},
        )
        for data in bad:
            with self.assertRaises(ProfileError, msg=str(data)):
                parse_profile("x", data)
        big = parse_profile("big", {"backend": "vm", "limits": {"disk_gb": 40}})
        small = parse_profile("small", {"backend": "vm", "limits": {"disk_gb": 10}})
        self.assertEqual(combine(big, small).disk_gb, 10)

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
        root = Path(tempfile.mkdtemp()) / "vm"
        with unittest.mock.patch.dict(os.environ, {"SOPHON_VM_DIR": str(root)}):
            for recipe, message in expected.items():
                code, output = vm_control(
                    "provision", recipe, name="unit-test-absent", timeout_s=30
                )
                self.assertEqual(code, 1, output)
                self.assertIn(message, output)
        self.assertFalse(Path(f"{root}-unit-test-absent").exists())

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


class BindingEdgeTests(unittest.TestCase):
    def test_a_quoted_lock_is_an_error_not_a_lock(self) -> None:
        bindings, errors = parse_bindings(
            [{"model": "hf:*", "sandbox": "vm", "lock": "no"}]
        )
        self.assertEqual(bindings, [])
        self.assertIn("lock must be true or false", errors[0])

    def test_agent_rows_do_not_match_the_top_level_chat(self) -> None:
        # Round 3, minor 2: the top-level chat's agent type field defaults to "general".
        parent = _state(model="gemma-4-12b")
        parent.harness.policy.assign = [{"agent": "general", "sandbox": "full"}]
        parent.harness.policy.sandbox = "read-only"
        parent.subagent_agent_type = "general"
        self.assertEqual(ensure_harness(parent).sandbox, "read-only")
        child = clone_child_session(parent, depth=1, seed=[], agent_type="general")
        self.assertEqual(ensure_harness(child).sandbox_profile.name, "read-only")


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
        # Raised to the VM, and offline: the child's own host shell had no network.
        self.assertEqual(
            name("lmstudio:gemma", floor=BUILTINS["vm"]), "workspace-write+vm"
        )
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
        self.assertIn("held to parent read-only", child.resolve_sandbox().source)
        loose = _state(model="gemma-4-12b", subagent_agent_type="")
        ensure_harness(loose).policy.sandbox = "full"
        relaxed = ensure_harness(
            clone_child_session(loose, depth=1, seed=[], agent_type="research")
        )
        self.assertEqual(
            (relaxed.sandbox, relaxed.resolve_sandbox().source),
            ("workspace-write", "binding agent=research"),
        )


_FLOOR_PROFILES = {
    "offline": {"backend": "bwrap", "workspace": "ro", "net": "none", "tools": ["shell_*", "subagent*"],
                "limits": {"timeout_s": 10}},
    "vmoff": {"backend": "vm", "net": "none"},
    "slow": {"backend": "auto", "workspace": "ro", "limits": {"timeout_s": 600}},
}  # fmt: skip


class ChildFloorTests(unittest.TestCase):
    """A child never runs looser than its parent on any axis (review of PR #8, blocker 1)."""

    def _child(self, parent: str, child: str):
        profiles, _ = parse_profiles(_FLOOR_PROFILES)
        bindings, _ = parse_bindings([{"agent": "research", "sandbox": child}])
        return resolve(default="full", raw_profiles=_FLOOR_PROFILES, bindings=bindings, override=None,
                       route="hf:x", agent_type="research", floor=profiles[parent])  # fmt: skip

    def test_tools_net_and_limits_of_the_parent_hold_in_the_child(self) -> None:
        for child in ("read-only", "vm", "slow", "full"):
            got = self._child("offline", child).profile
            for tool in ("web_search", "gmail_read", "editor_propose_edit"):
                self.assertFalse(got.allows_tool(tool), (child, tool))
            self.assertTrue(got.allows_tool("shell_exec"), child)
            self.assertEqual((got.net, got.timeout_s), ("none", 10), child)
        self.assertEqual(self._child("offline", "vm").profile.mode, "vm")
        self.assertEqual(self._child("vmoff", "vm").profile.net, "none")

    def test_a_child_keeps_every_layer_its_parent_runs_in(self) -> None:
        # Round 3, N1: a read-only child on Landlock alone under a bubblewrap parent dropped
        # bubblewrap, and with it the empty network namespace.
        ll = parse_profile("ll", {"backend": "landlock", "workspace": "ro"})
        for parent, backend in (("workspace-write", "auto"), ("read-only", "auto")):
            held = combine(ll, BUILTINS[parent])
            self.assertEqual((held.mode, held.backend), ("read-only", backend))
        held = combine(ll, parse_profile("bw", {"backend": "bwrap", "workspace": "rw"}))
        self.assertEqual(held.backend, "bwrap")
        self.assertEqual(combine(BUILTINS["read-only"], ll).backend, "auto")
        # A VM under a host shell profile, or a host shell profile under a VM, is offline.
        for child, parent in (("vm", "workspace-write"), ("read-only", "vm")):
            held = combine(BUILTINS[child], BUILTINS[parent])
            self.assertEqual((held.mode, held.net), ("vm", "none"), (child, parent))
        self.assertEqual(combine(BUILTINS["vm"], BUILTINS["full"]).net, "full")

    def test_a_stricter_parent_keeps_the_child_s_own_limits(self) -> None:
        got = self._child(
            "vm", "offline"
        ).profile  # raised to vm, but still offline's tools and net
        self.assertEqual(got.mode, "vm")
        self.assertFalse(got.allows_tool("web_search"))
        self.assertFalse(got.allows_tool("vault_read"))
        self.assertIn("held to parent vm", self._child("vm", "offline").source)

    def test_both_tool_lists_have_to_match(self) -> None:
        a = parse_profile("a", {"tools": ["shell_*", "vault_*"]})
        b = parse_profile("b", {"tools": ["vault_*", "web_*"]})
        held = combine(a, b)
        self.assertEqual(
            [held.allows_tool(t) for t in ("vault_read", "shell_exec", "web_search")],
            [True, False, False],
        )
        self.assertEqual(
            combine(BUILTINS["read-only"], BUILTINS["read-only"]), BUILTINS["read-only"]
        )

    def test_a_parent_without_a_valid_profile_has_a_child_without_one(self) -> None:
        parent = _state(model="gemma-4-12b")
        parent.harness.policy.sandbox = "no-such-profile"
        child = ensure_harness(
            clone_child_session(parent, depth=1, seed=[], agent_type="research")
        )
        self.assertIsNone(child.sandbox_profile)
        self.assertIn("parent", child.resolve_sandbox().error)
        verdict = child.authorize(
            "vault_read", {"path": "a.md"}, cwd=child.project_root, ask=None
        )
        self.assertFalse(verdict.allowed)


class MalformedPolicyTests(unittest.TestCase):
    """Whatever a repo's harness.yaml holds, the answer is a refusal, never a traceback (PR #8 M3)."""

    WEIRD = (
        {"sandboxes": {1: "a", "b": {1: "x"}}},
        {"sandboxes": {"c": {"limits": {2: 3, "timeout_s": 5}}}},
        {"assign": [{1: "x", "model": "hf:*", "sandbox": "read-only"}]},
        {"sandboxes": {"d": {"backend": "bwrap", None: 1}}, "sandbox": "d"},
    )

    def test_mixed_keys_never_raise(self) -> None:
        from harness.policy import policy_from_mapping
        from harness.sandbox_commands import sandbox_command

        for raw in self.WEIRD:
            harness = Harness(
                project_root=Path(tempfile.mkdtemp()), policy=policy_from_mapping(raw)
            )
            harness.route = "hf:x"
            harness.resolve_sandbox()
            harness.describe()
            harness.authorize(
                "shell_exec", {"command": "ls"}, cwd=harness.project_root, ask=None
            )
            for arg in ("", "list", "default", "assign read-only", "read-only"):
                sandbox_command(harness, arg)

    def test_an_exception_while_resolving_is_a_refusal(self) -> None:
        harness = _state().harness
        with unittest.mock.patch(
            "harness.sandbox_profile.resolve", side_effect=RuntimeError("boom")
        ):
            resolution = harness.resolve_sandbox()
            verdict = harness.authorize(
                "vault_read", {"path": "a"}, cwd=harness.project_root, ask=None
            )
        self.assertIsNone(resolution.profile)
        self.assertIn("boom", resolution.error)
        self.assertFalse(verdict.allowed)

    def test_tag_errors_in_yaml_close_the_policy(self) -> None:
        root = Path(tempfile.mkdtemp())
        (root / ".sophon").mkdir()
        for text in ("sandbox: !!int abc\n", "when: !!timestamp nope\n"):
            (root / ".sophon" / "harness.yaml").write_text(text, encoding="utf-8")
            self.assertIn("not valid YAML", load_policy(root).problem, text)

    def test_persist_refuses_a_broken_local_file_and_leaves_it_alone(self) -> None:
        from harness.sandbox_commands import sandbox_command

        harness = _state().harness
        local = harness.project_root / ".sophon" / "harness.local.yaml"
        local.parent.mkdir()
        for text in ("assign: [\n", "\xff\xfe", "assign: {model: x}\n"):
            local.write_bytes(text.encode("latin-1"))
            harness.sandbox_override = "read-only"
            lines, _ = sandbox_command(harness, "persist")
            self.assertTrue(lines[0].startswith("error: cannot persist"), (text, lines))
            self.assertEqual(local.read_bytes(), text.encode("latin-1"))


class MalformedSettingsTests(unittest.TestCase):
    """A setting that cannot be read never turns into full or into "every tool" (PR #8 M1, M2)."""

    def _harness(self, text: str) -> Harness:
        import yaml

        from harness.policy import policy_from_mapping

        harness = Harness(
            project_root=Path(tempfile.mkdtemp()),
            policy=policy_from_mapping(yaml.safe_load(text)),
        )
        harness.route = "hf:x"
        return harness

    def test_unreadable_sections_rows_and_defaults_resolve_to_an_error(self) -> None:
        from harness.sandbox_commands import sandbox_command

        cases = [
            *(f"sandbox: {v}\n" for v in ("off", "no", "false", "[]", "{}", "''", "~")),
            "assign: {model: 'hf:*', sandbox: read-only, lock: true}\n",
            "sandboxes: [reader]\n",
            "assign:\n  - {model: 'hf:*', sandbox: read-only, locked: true}\n",
            "assign:\n  - {model: 'hf:*', sandbox: read-only, lock: true, note: hi}\n",
        ]
        for text in cases:
            harness = self._harness(text)
            resolution = harness.resolve_sandbox()
            self.assertIsNone(resolution.profile, text)
            self.assertTrue(
                resolution.error.startswith("error: sandbox unavailable ("), text
            )
            verdict = harness.authorize(
                "vault_read", {"path": "a"}, cwd=harness.project_root, ask=None
            )
            self.assertFalse(verdict.allowed, text)
            listing = "\n".join(sandbox_command(harness, "list")[0])
            self.assertIn("no tool runs until these are fixed", listing, text)

    def test_yaml_booleans_for_net_mean_what_they_say(self) -> None:
        import yaml

        for word, expected in (
            ("no", "none"),
            ("off", "none"),
            ("false", "none"),
            ("yes", "full"),
            ("none", "none"),
        ):
            data = yaml.safe_load(f"net: {word}\n")
            self.assertEqual(parse_profile("p", data).net, expected, word)
        for word in ("null", "~", "''", "[]"):
            with self.assertRaises(ProfileError, msg=word):
                parse_profile("p", yaml.safe_load(f"net: {word}\n"))

    def test_empty_tools_or_backend_are_errors_not_defaults(self) -> None:
        for data in (
            {"tools": []},
            {"backend": ""},
            {"backend": None},
            {"backend": False},
        ):
            with self.assertRaises(ProfileError, msg=repr(data)):
                parse_profile("p", data)


class NameTests(unittest.TestCase):
    """Two spellings of one name, and routes with glob characters (PR #8 M4)."""

    def test_colliding_names_resolve_to_neither(self) -> None:
        for raw in (
            {"p": {"backend": "bwrap", "net": "none"}, "P": {"backend": "full"}},
            {"a_b": {"workspace": "ro"}, "a-b": {"backend": "full"}},
            {"p": {"backend": "nope"}, "P": {"backend": "full"}},
        ):
            name = canonical_name(next(iter(raw)))
            got = resolve(
                default=name, raw_profiles=raw, bindings=[], override=None, route="hf:x"
            )
            self.assertIsNone(got.profile, raw)
            self.assertIn("error: sandbox unavailable", got.error)

    def test_a_key_given_twice_closes_the_policy(self) -> None:
        root = Path(tempfile.mkdtemp())
        (root / ".sophon").mkdir()
        text = "sandboxes:\n  p: {backend: bwrap, net: none}\n  p: {backend: full}\nsandbox: p\n"
        (root / ".sophon" / "harness.yaml").write_text(text, encoding="utf-8")
        self.assertIn("duplicate key 'p'", load_policy(root).problem)

    def test_routes_with_glob_characters_match_as_written(self) -> None:
        from harness.sandbox_commands import sandbox_command

        harness = _state(model="Qwen[8B]").harness
        harness.route = "lmstudio:Qwen[8B]"
        sandbox_command(harness, "assign read-only")
        self.assertEqual(harness.resolve_sandbox().profile.name, "read-only")
        harness.route = "lmstudio:Qwen8"
        self.assertNotEqual(
            harness.resolve_sandbox().source.split()[0:2],
            ["binding", "model=lmstudio:Qwen[[]8B]"],
        )
        bindings, _ = parse_bindings(
            [{"model": "lmstudio:Qwen[8B]", "sandbox": "read-only", "lock": True}]
        )
        self.assertTrue(bindings[0].matches("lmstudio:Qwen[8B]", ""))


if __name__ == "__main__":
    unittest.main()
