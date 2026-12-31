"""Skills in the message box of the app: which there are, and what "/name" sends."""

from __future__ import annotations

import io
import json
import os
import random
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from serve_fakes import ScriptedEngine

from cli.serve.app import ServeApp
from cli.serve.security import TOKEN_HEADER, RequestRefused
from cli.serve.sessions import SessionStore
from cli.serve.skill_tasks import (
    COMMAND,
    MAX_SKILL_CHARS,
    NoSkill,
    skill_task,
    skills_of,
)
from processing.text.skills.catalog import SkillCatalog
from processing.text.skills.spec import parse_skill

PORT = 8123


def _write(folder: Path, name: str, body: str = "Do it well.") -> None:
    (folder / name).mkdir(parents=True)
    text = f"---\nname: {name}\ndescription: What {name}\n  is for.\n---\n\n{body}\n"
    (folder / name / "SKILL.md").write_text(text, encoding="utf-8")


class _Skills(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name).resolve() / "home"
        self.project = Path(folder.name).resolve() / "project"
        self.project.mkdir()
        self.trusted = False
        env = {k: v for k, v in os.environ.items() if k != "SOPHON_SKILLS_DIRS"}
        for patch in (
            mock.patch.dict(os.environ, env, clear=True),
            mock.patch.object(Path, "home", classmethod(lambda cls: self.home)),
            mock.patch(
                "cli.rules_commands.project_skills_trusted",
                side_effect=lambda _root: self.trusted,
            ),
            mock.patch(
                "cli.chat.prepare_user_message_text",
                side_effect=lambda _state, text: text,
            ),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        _write(self.home / ".sophon" / "skills", "tidy")
        _write(self.project / ".sophon" / "skills", "deploy")
        self.state = SimpleNamespace(skill_catalog=SkillCatalog(self.project).refresh())


class SkillTests(_Skills):
    def test_the_skills_of_a_project_need_its_trust(self) -> None:
        self.assertEqual(
            skills_of(self.state), [{"name": "tidy", "about": "What tidy is for."}]
        )
        with self.assertRaises(NoSkill):
            skill_task(self.state, "deploy", "")
        self.trusted = True
        self.assertEqual(
            [one["name"] for one in skills_of(self.state)], ["deploy", "tidy"]
        )
        self.trusted = False
        self.assertEqual([one["name"] for one in skills_of(self.state)], ["tidy"])

    def test_a_new_skill_is_there_at_once(self) -> None:
        _write(self.home / ".sophon" / "skills", "fresh", "Fresh steps.")
        said = skill_task(self.state, "Fresh", " the readme\n")
        self.assertIn('Follow the skill "fresh"', said)
        self.assertIn("<skill>\nFresh steps.\n</skill>", said)
        self.assertTrue(said.endswith("What I want:\nthe readme"))
        self.assertIn("nothing more", skill_task(self.state, "fresh", " "))

    def test_what_cannot_be_used_is_said(self) -> None:
        with self.assertRaisesRegex(NoSkill, 'no command or skill "/nope"'):
            skill_task(self.state, "nope", "x")
        _write(self.home / ".sophon" / "skills", "long", "x" * (MAX_SKILL_CHARS + 1))
        with self.assertRaisesRegex(NoSkill, "longer than"):
            skill_task(self.state, "long", "")
        self.state.skill_catalog = None  # SOPHON_SKILLS=0
        self.assertEqual(skills_of(self.state), [])
        with self.assertRaises(NoSkill):
            skill_task(self.state, "tidy", "")

    def test_any_file_is_read_without_an_error(self) -> None:
        dice = random.Random(3)
        path = self.home / ".sophon" / "skills" / "tidy" / "SKILL.md"
        whole = path.read_bytes()
        for _ in range(1500):
            data = bytearray(whole)
            for _ in range(dice.randrange(1, 12)):
                data[dice.randrange(len(data))] = dice.randrange(256)
            path.write_bytes(bytes(data))
            for one in skills_of(self.state):
                json.dumps(one).encode("utf-8")
                skill_task(self.state, one["name"], "x")

    def test_a_damaged_skill_does_not_hide_the_others(self) -> None:
        skills = self.home / ".sophon" / "skills"
        words = (
            "2026-02-30", "0x_", "!!int foo", "!!float x", "!!timestamp foo", "!!bool maybe",
            "{!!bool maybe: 1}", "[" * 5000, "&a [*a]", "!!binary ü", "0x" + "f" * 6000, "? [1]",
        )  # fmt: skip
        for number, word in enumerate(words):
            for key in ("updated", "name", "description", "metadata", "license"):
                folder = skills / f"bad-{number}-{key}"
                folder.mkdir()
                text = f"---\nname: bad\ndescription: x\n{key}: {word}\n---\nBody\n"
                (folder / "SKILL.md").write_text(text, encoding="utf-8")
        closed = skills / "closed"
        closed.mkdir()
        closed.chmod(0)
        self.addCleanup(closed.chmod, 0o700)
        self.assertIn("tidy", [one["name"] for one in skills_of(self.state)])
        self.assertIn("Follow the skill", skill_task(self.state, "tidy", "x"))

    def test_a_closed_project_folder_does_not_hide_the_others(self) -> None:
        closed = self.project / ".sophon"
        closed.mkdir(exist_ok=True)
        closed.chmod(0)
        self.addCleanup(closed.chmod, 0o700)
        self.assertIn("tidy", [one["name"] for one in skills_of(self.state)])

    def test_no_front_matter_raises(self) -> None:
        dice = random.Random(5)
        parts = [
            "a: ", "!!", "int ", "bool ", "timestamp ", "2026-02-30", "0x_", "[", "{", "&a ", "*a",
            "\n", "- ", "? ", ": ", "name: tidy\n", "description: x\n", "metadata: ", "ü", "\t", "'",
        ]  # fmt: skip
        for _ in range(10_000):
            text = "".join(dice.choices(parts, k=dice.randrange(1, 14)))
            spec, error = parse_skill(
                f"---\nname: t\ndescription: d\n{text}\n---\nBody"
            )
            self.assertEqual(spec is None, error is not None)

    def test_a_path_is_no_command(self) -> None:
        for text in ("/Users/me/a.pdf what", "see /tidy", "/", "//tidy", "/größe"):
            self.assertIsNone(COMMAND.match(text), text)
        self.assertEqual(COMMAND.match(" /tidy-up\nnow")[1], "tidy-up")
        self.assertEqual(COMMAND.match("/3d-print it")[1], "3d-print")


class _Engine(ScriptedEngine):
    skills_state: object = None

    def run_turn(self, text: str, shown: str = "") -> None:
        self.shown = shown
        super().run_turn(text)

    def skills(self) -> list[dict[str, str]]:
        return skills_of(self.skills_state)

    def skill_task(self, name: str, rest: str) -> str:
        return skill_task(self.skills_state, name, rest)


class RouteTests(_Skills):
    def setUp(self) -> None:
        super().setUp()
        self.engines: list[_Engine] = []

        def factory(bus: object, approvals: object) -> _Engine:
            self.engines.append(_Engine(bus, approvals))
            self.engines[-1].skills_state = self.state
            return self.engines[-1]

        store = SessionStore(factory, approval_timeout_s=1)
        self.addCleanup(store.close)
        self.app = ServeApp(token="t" * 43, port=PORT, store=store)
        self.id = store.create().session_id

    def call(
        self, method: str, action: str, body: dict | None = None
    ) -> tuple[int, str]:
        data = json.dumps(body or {}).encode()
        headers = {
            "Host": f"127.0.0.1:{PORT}",
            "Origin": f"http://127.0.0.1:{PORT}",
            "Content-Type": "application/json",
            "Content-Length": str(len(data)),
            TOKEN_HEADER: "t" * 43,
        }
        path = f"/api/sessions/{self.id}/{action}"
        try:
            reply = self.app.handle(method, path, {}, headers, io.BytesIO(data))
        except RequestRefused as refused:
            return refused.status, str(refused)
        return reply.status, reply.body.decode()

    def test_half_a_character_does_not_stop_the_list(self) -> None:
        folder = self.home / ".sophon" / "skills" / "odd"
        folder.mkdir()
        for key in ("description", "license", "metadata", "compatibility"):
            lines = {"name": "odd", "description": "x", key: '"a \\uD800 b"'}
            front = "\n".join(f"{name}: {value}" for name, value in lines.items())
            (folder / "SKILL.md").write_text(
                f"---\n{front}\n---\nBody", encoding="utf-8"
            )
            status, said = self.call("GET", "skills")
            self.assertEqual(status, 200)
            names = [one["name"] for one in json.loads(said)["skills"]]
            self.assertIn("tidy", names)
            self.assertEqual("odd" in names, key != "description")

    def test_the_chat_shows_what_was_typed(self) -> None:
        status, said = self.call("GET", "skills")
        self.assertEqual((status, json.loads(said)["skills"][0]["name"]), (200, "tidy"))
        self.assertEqual(self.call("POST", "skills")[0], 405)
        status, said = self.call("POST", "messages", {"text": "/model x"})
        self.assertEqual(status, 400)
        self.assertIn('no command or skill "/model"', said)
        self.assertEqual(self.call("POST", "messages", {"text": "/tidy now"})[0], 202)
        engine = self.engines[0]
        for _ in range(100):
            if engine.remembered:
                break
            engine.stop.wait(0.02)
        self.assertEqual(engine.shown, "/tidy now")
        self.assertIn("Do it well.", engine.remembered[0]["content"])


if __name__ == "__main__":
    unittest.main()
