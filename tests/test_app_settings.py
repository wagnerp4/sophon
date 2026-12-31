"""The settings of the app: tools, keys, and which key sends."""

from __future__ import annotations

import io
import json
import os
import random
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from cli.serve.app import ServeApp
from cli.serve.app_keys import key_kinds
from cli.serve.app_settings import GROUPS, AppSettings
from cli.serve.controls import ChangeRefused
from cli.serve.security import TOKEN_HEADER, RequestRefused
from cli.serve.sessions import SessionStore

KEY = "sk-" + "a1B2c3D4" * 5
PORT = 8123


class _Fixture(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.project = self.root / "project"
        self.project.mkdir()
        self.env = self.root / "keys" / ".env"
        self.path = self.root / "home" / "app-preferences.json"
        env = {
            k: v
            for k, v in os.environ.items()
            if k not in {name for kind in key_kinds() for name in kind.names}
            and k not in {group.setting for group in GROUPS}
        }
        for patch in (
            mock.patch.dict(os.environ, {**env, "HOME": str(self.root)}, clear=True),
            mock.patch("utils.device.env_bootstrap.DOTENV_LOAD_PATH", self.env),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        self.settings = AppSettings(self.path)

    def tool(self, name: str) -> dict:
        return next(row for row in self.settings.data()["tools"] if row["id"] == name)

    def key(self, name: str) -> dict:
        return next(row for row in self.settings.data()["keys"] if row["id"] == name)


class AppSettingsTests(_Fixture):
    def test_a_tool_is_switched_and_kept_for_the_next_start(self) -> None:
        from integrations.shell.runner import shell_tools_enabled

        self.assertFalse(self.tool("shell")["on"])
        self.settings.change("tool", "shell", True)
        self.settings.change("send", "send", "command")
        self.settings.change("tool", "arxiv", False)
        self.assertEqual(
            self.settings.data()["send"], "command", "one change keeps the others"
        )
        self.assertTrue(self.settings.data()["tell"], "on until the user says no")
        self.settings.change("tell", "tell", False)
        self.assertFalse(AppSettings(self.path).data()["tell"])
        with self.assertRaises(ChangeRefused):
            self.settings.change("tell", "tell", "no")
        self.assertTrue(shell_tools_enabled())
        self.assertTrue(self.tool("shell")["on"])
        os.environ["SOPHON_SHELL_TOOLS"] = "0"  # what .env says at the next start
        os.environ.pop("SOPHON_ARXIV_TOOLS")
        AppSettings(self.path).start(self.project)
        self.assertTrue(shell_tools_enabled())
        self.assertEqual(os.environ["SOPHON_ARXIV_TOOLS"], "0")
        self.assertNotIn("SOPHON_GITHUB_TOOLS", os.environ, "what nobody chose stays")

    def test_the_kept_tools_count_once_for_each_start(self) -> None:
        self.settings.change("tool", "shell", True)
        again = AppSettings(self.path)
        again.start(self.project)
        os.environ["SOPHON_SHELL_TOOLS"] = "0"
        again.start(self.project)
        self.assertEqual(os.environ["SOPHON_SHELL_TOOLS"], "0")

    def test_a_file_that_commands_can_write_switches_nothing_on(self) -> None:
        inside = self.project / "app-preferences.json"
        inside.write_text('{"tools":{"shell":true,"github":false}}', encoding="utf-8")
        AppSettings(inside).start(self.project)
        self.assertNotIn("SOPHON_SHELL_TOOLS", os.environ)
        self.assertEqual(os.environ["SOPHON_GITHUB_TOOLS"], "0")
        self.settings.change("tool", "shell", True)
        for folders in ((self.project, self.root), (self.project, None)):
            os.environ.pop("SOPHON_SHELL_TOOLS")
            AppSettings(self.path).start(*folders)
            self.assertNotIn(
                "SOPHON_SHELL_TOOLS", os.environ, "the workspace counts too"
            )
            os.environ["SOPHON_SHELL_TOOLS"] = ""

    @unittest.skipIf(os.name == "nt", "Windows has no such files")
    def test_a_ring_of_links_or_a_pipe_stops_nothing(self) -> None:
        self.path.parent.mkdir()
        self.path.symlink_to(self.path)
        AppSettings(self.path).start(self.project)
        self.path.unlink()
        os.mkfifo(self.path)
        AppSettings(self.path).start(self.project)
        self.env.parent.mkdir()
        os.mkfifo(self.env)
        with self.assertRaises(ChangeRefused):
            self.settings.change("key", "openai", KEY)
        self.assertEqual(self.settings.data()["send"], "enter")
        self.assertNotIn("SOPHON_SHELL_TOOLS", os.environ)

    def test_an_empty_variable_shows_what_the_tools_do(self) -> None:
        from cli.tool_switches import switched_off

        for group, tool in {"web": "web_search", "arxiv": "arxiv_search", "shell": "shell_exec"}.items():  # fmt: skip
            os.environ[next(g.setting for g in GROUPS if g.id == group)] = ""
            self.assertEqual(
                self.tool(group)["on"], switched_off(tool, voice={}) is None, group
            )

    def test_every_switch_does_what_its_tools_look_at(self) -> None:
        from cli.tool_switches import switched_off

        names = {
            "shell": "shell_exec",
            "editor": "editor_read",
            "web": "web_search",
            "arxiv": "arxiv_search",
            "github": "github_repos",
            "obsidian": "vault_read",
            "zotero": "zotero_read",
            "memory": "memory_view",
            "skills": "skill_list",
            "subagents": "subagent",
        }
        for group, tool in names.items():
            with self.subTest(group):
                self.settings.change("tool", group, True)
                self.assertIsNone(switched_off(tool, voice={}))
                self.settings.change("tool", group, False)
                self.assertIn("switched off", switched_off(tool, voice={}) or "")

    def test_what_a_tool_needs_is_said(self) -> None:
        self.assertIn("GitHub key", self.tool("github")["needs"])
        os.environ["GH_TOKEN"] = "x" * 20
        self.assertEqual(self.tool("github")["needs"], "")

    def test_a_key_is_saved_shown_as_saved_and_removed(self) -> None:
        self.env.parent.mkdir()
        self.env.write_text("# mine\nOTHER=1\n", encoding="utf-8")
        said = self.settings.change("key", "openai", f" {KEY}\n")
        self.assertEqual(os.environ["SOPHON_OPENAI_API_KEY"], KEY)
        self.assertIn(KEY, self.env.read_text(encoding="utf-8"))
        self.assertTrue(self.key("openai")["removable"])
        self.assertNotIn(KEY, said + json.dumps(self.settings.data()))
        self.assertFalse(self.path.exists(), "the settings file holds no key")
        self.assertEqual(self.settings.change("key", "openai", None), "Removed.")
        self.assertEqual(self.env.read_text(encoding="utf-8"), "# mine\nOTHER=1\n")
        self.assertFalse(self.key("openai")["saved"])
        self.assertNotIn("SOPHON_OPENAI_API_KEY", os.environ)

    def next_start(self) -> dict:
        from dotenv import dotenv_values

        return dict(dotenv_values(self.env, encoding="utf-8-sig"))

    def test_the_next_start_reads_the_new_key_whatever_the_file_held(self) -> None:
        self.env.parent.mkdir()
        name, old = "SOPHON_OPENAI_API_KEY", "sk-old-old-old"
        around = "# a\nA='x y'  # b\n\n"
        for before in (
            f"{name}=\n{name}={old}\n", f"{name}={old}\nexport {name}={old}", f"export\t{name}='{old}'\r\n",
            f"'{name}'={old}\n", f'{name}="{old}\nmore"\n', "\ufeff", "", "not a line\n", "LAST=1",
        ):  # fmt: skip
            for value in (
                KEY,
                "sk-#a'b\"c\\d$HOME#",
                "ends-with-backslash\\",
                "two-backslashes-\\\\n",
            ):
                with self.subTest(before=before, value=value):
                    self.env.write_bytes((before + "\n" + around).encode())
                    self.settings.change("key", "openai", value)
                    self.assertEqual(self.next_start()[name], value)
                    self.assertEqual(self.next_start()["A"], "x y")
                    self.assertIn(around, self.env.read_text(encoding="utf-8"))
                    self.assertNotIn(old, self.env.read_text(encoding="utf-8"))
                    self.settings.change("key", "openai", None)
                    self.assertNotIn(name, self.next_start())
                    self.assertFalse(self.key("openai")["saved"])
        self.env.write_text("LAST=1", encoding="utf-8")
        self.settings.change("key", "openai", KEY)
        self.assertEqual(self.next_start(), {"LAST": "1", name: KEY})

    def test_removing_takes_every_name_and_leaves_the_empty_lines(self) -> None:
        self.env.parent.mkdir()
        text = "A=1\n\nOPENAI_API_KEY=sk-1\n\nB=2\nSOPHON_OPENAI_API_KEY=sk-2\n"
        self.env.write_text(text, encoding="utf-8")
        self.settings.change("key", "openai", None)
        self.assertEqual(self.env.read_text(encoding="utf-8"), "A=1\n\n\nB=2\n")

    def test_a_failed_write_loses_nothing(self) -> None:
        self.env.parent.mkdir()
        self.env.write_text("A=1\n", encoding="utf-8")
        with (
            mock.patch(
                "cli.serve.app_keys.os.replace",
                side_effect=OSError(28, "No space left"),
            ),
            self.assertRaises(ChangeRefused) as refused,
        ):
            self.settings.change("key", "openai", KEY)
        self.assertNotIn(KEY, str(refused.exception))
        self.assertEqual([p.name for p in self.env.parent.iterdir()], [".env"])
        self.assertEqual(self.env.read_text(encoding="utf-8"), "A=1\n")
        self.assertNotIn("SOPHON_OPENAI_API_KEY", os.environ)

    @unittest.skipIf(os.name == "nt", "links need rights on Windows")
    def test_a_linked_key_file_stays_a_link(self) -> None:
        self.env.parent.mkdir()
        real = self.root / "real.env"
        real.write_text("A=1\n", encoding="utf-8")
        real.chmod(0o640)
        self.env.symlink_to(real)
        self.settings.change("key", "openai", KEY)
        self.assertTrue(self.env.is_symlink())
        self.assertIn(KEY, real.read_text(encoding="utf-8"))
        self.assertEqual(real.stat().st_mode & 0o777, 0o640)

    def test_a_replaced_key_stays_where_it_was(self) -> None:
        self.env.parent.mkdir()
        old = "A=1\n\nSOPHON_OPENAI_API_KEY=old\nB=${SOPHON_OPENAI_API_KEY}\nSOPHON_OPENAI_API_KEY=older\nC=3"
        self.env.write_text(old, encoding="utf-8")
        self.settings.change("key", "openai", KEY)
        self.assertEqual(
            self.env.read_text(encoding="utf-8"),
            f"A=1\n\nSOPHON_OPENAI_API_KEY={KEY}\nB=${{SOPHON_OPENAI_API_KEY}}\nC=3",
        )

    def test_a_key_file_that_links_to_itself_is_refused(self) -> None:
        self.env.parent.mkdir()
        self.env.symlink_to(self.env)
        for value in (KEY, None):
            with self.assertRaises(ChangeRefused) as caught:
                self.settings.change("key", "openai", value)
            self.assertIn("could not be saved", str(caught.exception))
        self.assertTrue(self.env.is_symlink())

    def test_the_file_that_the_next_start_reads_is_the_one_written(self) -> None:
        named = self.root / "named" / "my.env"
        with mock.patch("utils.device.env_bootstrap.DOTENV_LOAD_PATH", None):
            os.environ["SOPHON_ENV_FILE"] = str(named)
            self.settings.change("key", "openai", KEY)
        self.assertIn(KEY, named.read_text(encoding="utf-8"))

    @unittest.skipIf(os.name == "nt", "Windows has no such modes")
    def test_a_new_key_file_is_for_the_user_alone(self) -> None:
        self.settings.change("key", "obsidian", KEY)
        self.assertEqual(self.env.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.tool("obsidian")["needs"], "")

    def test_a_key_from_outside_is_named_and_not_removed(self) -> None:
        os.environ["OPENAI_API_KEY"] = KEY
        row = self.key("openai")
        self.assertEqual((row["saved"], row["removable"], row["outside"]), (True, False, "OPENAI_API_KEY"))  # fmt: skip
        with self.assertRaises(ChangeRefused):
            self.settings.change("key", "openai", None)
        self.settings.change("key", "openai", KEY)
        self.assertIn(
            "OPENAI_API_KEY still", self.settings.change("key", "openai", None)
        )

    def test_a_refused_key_leaves_the_old_one(self) -> None:
        new = "ghp_" + "b" * 30

        def github(_method: str, _path: str, *, token: str) -> tuple:
            self.assertEqual(token, new)
            self.assertNotEqual(
                os.environ.get("SOPHON_GITHUB_TOKEN"), new, "not used yet"
            )
            if (
                self.env.exists()
            ):  # another program saves something while GitHub is asked
                self.env.write_text(old + "LATER=1\n", encoding="utf-8")
            return code, None, ""

        code = 401
        old = "SOPHON_GITHUB_TOKEN=ghp_old_old_old\n"
        with mock.patch("integrations.github.client.github_request", github):
            with self.assertRaises(ChangeRefused):
                self.settings.change("key", "github", "ghp_" + "b" * 30)
            self.assertFalse(self.env.exists())
            self.assertNotIn("SOPHON_GITHUB_TOKEN", os.environ)
            self.env.parent.mkdir()
            self.env.write_text(old, encoding="utf-8")
            os.environ["SOPHON_GITHUB_TOKEN"] = "ghp_old_old_old"
            with self.assertRaises(ChangeRefused) as refused:
                self.settings.change("key", "github", "ghp_" + "b" * 30)
            self.assertNotIn("bbbb", str(refused.exception))
            self.assertEqual(self.env.read_text(encoding="utf-8"), old + "LATER=1\n")
            self.assertEqual(os.environ["SOPHON_GITHUB_TOKEN"], "ghp_old_old_old")
            code = 0  # no answer
            self.settings.change("key", "github", new)
        self.assertEqual(self.next_start(), {"SOPHON_GITHUB_TOKEN": new, "LATER": "1"})

    def test_hugging_face_can_refuse_too(self) -> None:
        with (
            mock.patch("cli.key_prompt._check_huggingface", return_value=(False, "no")),
            self.assertRaises(ChangeRefused),
        ):
            self.settings.change("key", "huggingface", "hf_" + "b" * 30)
        self.assertFalse(self.env.exists())

    def test_no_key_goes_where_git_takes_it_along(self) -> None:
        self.env.parent.mkdir()
        subprocess.run(
            ["git", "init", "-q", str(self.env.parent)], check=True, timeout=20
        )
        with self.assertRaises(ChangeRefused) as refused:
            self.settings.change("key", "openai", KEY)
        self.assertIn("commit", str(refused.exception))
        self.assertFalse(self.env.exists())
        repo, deep = self.env.parent, self.env.parent / "new" / "deeper" / ".env"
        link = self.root / "link.env"
        targets = [deep]
        if os.name != "nt":
            link.symlink_to(repo / "real.env")
            targets.append(link)
        for path in targets:
            held = mock.patch("utils.device.env_bootstrap.DOTENV_LOAD_PATH", path)
            with held, self.assertRaises(ChangeRefused):
                self.settings.change("key", "openai", KEY)
        self.assertEqual([p.name for p in repo.iterdir()], [".git"])
        (self.env.parent / ".gitignore").write_text(".env\n", encoding="utf-8")
        self.settings.change("key", "openai", KEY)
        self.assertTrue(self.env.exists())

    def test_what_is_no_setting_changes_nothing(self) -> None:
        bad = [
            ("tool", "shell", "yes"), ("tool", "nope", True), ("tool", "shell", None), ("send", "send", "x"),
            ("send", "send", []), ("key", "nope", KEY), ("key", "openai", "short"), ("key", "openai", 5),
            ("key", "openai", "a b" * 9), ("key", "obsidian", "a b" * 9), ("key", "obsidian", "sk-${HOME}-1234"), ("key", "openai", KEY + "\nX=1"), ("key", "openai", "é" * 20),
            ("key", "openai", "a" * 2000), ("mode", "x", True),
        ]  # fmt: skip
        before = dict(os.environ)
        for change in bad:
            with self.subTest(change[:2]), self.assertRaises(ChangeRefused):
                self.settings.change(*change)
        self.assertEqual(dict(os.environ), before)
        self.assertFalse(self.path.exists() or self.env.exists())

    def test_a_damaged_file_never_stops_the_app(self) -> None:
        good = b'{"tools":{"shell":true,"web":false},"send":"command"}'
        pick = random.Random(7)
        self.path.parent.mkdir()
        special = [b"[" * 40_000, b"\xff\xfe", b"[]", b'{"tools":[1],"send":{}}', b'{"tools":{"shell":1}}', b"1" * 5000]  # fmt: skip
        for at in range(1500):
            raw = special[at] if at < len(special) else bytearray(good)
            for _ in range(pick.randint(1, 4) if at >= len(special) else 0):
                raw[pick.randrange(len(raw))] = pick.randrange(256)
            self.path.write_bytes(bytes(raw))
            settings = AppSettings(self.path)
            settings.start(self.project)
            self.assertIn(settings._read()["send"], ("enter", "command"))
        self.path.unlink()
        self.path.mkdir()  # cannot be read or written
        with self.assertRaises(ChangeRefused):
            AppSettings(self.path).change("tool", "shell", True)


class SettingsRouteTests(_Fixture):
    """The same settings through the server."""

    def setUp(self) -> None:
        super().setUp()
        store = SessionStore(lambda *_: None, approval_timeout_s=1)  # type: ignore[arg-type]
        self.app = ServeApp(
            token="t" * 40, port=PORT, store=store, settings=self.settings
        )

    def call(self, method: str, body: object = None, **headers: str) -> dict:
        raw = json.dumps(body).encode()
        sent = {
            "Host": f"127.0.0.1:{PORT}",
            "Origin": f"http://127.0.0.1:{PORT}",
            TOKEN_HEADER: "t" * 40,
            "Content-Type": "application/json",
            "Content-Length": str(len(raw)),
            **headers,
        }
        reply = self.app.handle(method, "/api/settings", {}, sent, io.BytesIO(raw))
        return json.loads(reply.body)  # type: ignore[union-attr]

    def test_the_route_changes_a_setting_and_answers_with_all(self) -> None:
        self.assertEqual(self.call("GET")["send"], "enter")
        answer = self.call("POST", {"kind": "send", "name": "send", "value": "command"})
        self.assertEqual((answer["send"], answer["said"]), ("command", ""))
        answer = self.call("POST", {"kind": "key", "name": "openai", "value": KEY})
        self.assertNotIn(KEY, json.dumps(answer))

    def test_the_route_refuses_what_is_not_the_page(self) -> None:
        change = {"kind": "tool", "name": "shell", "value": True}
        for status, method, body, headers in (
            (403, "POST", change, {"Origin": "http://evil.example"}),
            (401, "POST", change, {TOKEN_HEADER: "x"}),
            (401, "GET", None, {TOKEN_HEADER: "x"}),
            (405, "PUT", change, {}),
            (400, "POST", {"kind": "key", "name": "openai"}, {}),
            (400, "POST", {"kind": 1, "name": "openai", "value": 1}, {}),
            (400, "POST", {**change, "value": "yes"}, {}),
        ):
            with (
                self.subTest((status, method)),
                self.assertRaises(RequestRefused) as refused,
            ):
                self.call(method, body, **headers)
            self.assertEqual(refused.exception.status, status)
        self.assertFalse(self.path.exists())


if __name__ == "__main__":
    unittest.main()
