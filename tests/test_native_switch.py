"""Changing the project of the app: what is offered, what is refused, and the start in the new folder."""

from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from serve_fakes import ScriptedEngine
from test_native_quit_route import PORT, TOKEN, _headers
from test_native_shell import FakeWebview

from cli.native import command as native_command
from cli.native.lock import project_lock
from cli.native.recent import load_recent, remember
from cli.native.state import lock_path_for
from cli.native.switch import ProjectSwitch, start_command
from cli.serve.app import ServeApp
from cli.serve.security import RequestRefused
from cli.serve.sessions import SessionBusy, SessionLimit, SessionStore

_TWO_STARTS = """
import os, sys
from pathlib import Path
src, root = sys.argv[1:3]
if not sys.argv[3:]:  # the first start: its folder is the user's own choice
    sys.path[:] = [entry for entry in sys.path if entry != os.getcwd()]
sys.path[:0] = [src]
import utils.device.env_bootstrap as boot
boot.sophon_project_root = lambda: Path(root) / "no-install"
from cli.native import command, switch

def run(context, project):
    found = sorted(k for k in os.environ if k.startswith("SOPHON_FROM_"))
    print(project.name, found, flush=True)
    return Path(root) / "b" if project.name == "a" else 0

command._run_in_project = run
import cli.native.shell as shell
shell.load_webview = lambda: None
real = switch.start_command
def again(folder, **options):
    made = real(folder, **options)
    at = made.index("app")
    return [sys.executable, "-P", __file__, src, root, *made[at:]]
switch.start_command = again
from cli.terminal import cli
cli(sys.argv[3:] or ["app"])
"""


class SwitchTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.state_dir = self.root / "state"
        self.here, self.there = self.root / "here", self.root / "there"
        for project in (self.there, self.here):
            project.mkdir()
            remember(self.state_dir / "recent.json", project)
        self.addCleanup(os.chdir, os.getcwd())
        path = list(sys.path)
        self.addCleanup(lambda: sys.path.__setitem__(slice(None), path))
        os.chdir(self.here)
        self.closed: list[int] = []
        self.answer: Path | None = None
        self.switch = ProjectSwitch(
            self.state_dir,
            choose=lambda: self.answer,
            close=lambda: self.closed.append(1),
        )
        self.store = SessionStore(ScriptedEngine, approval_timeout_s=5.0)
        self.addCleanup(self.store.close)
        self.app = ServeApp(
            token=TOKEN, port=PORT, store=self.store, projects=self.switch
        )

    def _send(self, method: str, body: object = None, **headers: str) -> dict:
        data = json.dumps(body).encode() if body is not None else b""
        reply = self.app.handle(
            method,
            "/api/app/project",
            {},
            _headers(**{"Content-Length": str(len(data)), **headers}),
            io.BytesIO(data),
        )
        return json.loads(reply.body)

    def _refused(self, body: object, **headers: str) -> RequestRefused:
        with self.assertRaises(RequestRefused) as refused:
            self._send("POST", body, **headers)
        self.assertEqual(self.closed, [])
        self.assertIsNone(self.switch.chosen)
        return refused.exception

    def test_the_recent_projects_are_offered_and_the_open_one_is_marked(self) -> None:
        offered = self._send("GET")["projects"]
        self.assertEqual(
            [(p["name"], p["current"]) for p in offered],
            [("here", True), ("there", False)],
        )

    def test_a_project_from_the_list_closes_the_window_and_is_next(self) -> None:
        self.assertEqual(
            self._send("POST", {"path": str(self.there)}), {"opening": True}
        )
        self.assertEqual((self.closed, self.switch.chosen), ([1], self.there))

    def test_a_folder_that_was_not_offered_is_refused(self) -> None:
        for path in (str(self.root), "/", "", "there", f"{self.there}/../there"):
            self.assertEqual(self._refused({"path": path}).status, 409)
        self.assertEqual(self._refused({"path": [str(self.there)]}).status, 400)

    def test_the_dialog_can_choose_any_folder_or_be_cancelled(self) -> None:
        self.assertEqual(self._send("POST", {}), {"opening": False})
        self.answer = self.here
        self.assertEqual(self._send("POST", {}), {"opening": False})
        self.assertEqual(self.closed, [])
        self.answer = self.root / "new"
        self.answer.mkdir()
        self.assertEqual(self._send("POST", {}), {"opening": True})
        self.assertEqual(self.switch.chosen, self.answer)

    def test_a_running_chat_keeps_the_project(self) -> None:
        self.store.create("busy")
        with mock.patch(
            "cli.serve.sessions.Session.running",
            new_callable=mock.PropertyMock,
            return_value=True,
        ):
            self.assertEqual(self._refused({"path": str(self.there)}).status, 409)

    def test_a_message_sent_while_the_dialog_is_open_keeps_the_project(self) -> None:
        idle, busy = self.store.create("idle"), self.store.create("busy")

        def answer() -> Path:
            busy.retire()  # as a turn that starts now
            return self.there

        self.switch._choose = answer
        self.assertEqual(self._refused({}).status, 409)
        self.assertFalse(idle.running, "the other chat goes on")

    def test_nothing_starts_after_the_change_is_accepted(self) -> None:
        session = self.store.create("one")
        self._send("POST", {"path": str(self.there)})
        with self.assertRaises(SessionBusy):
            session.submit("late")
        with self.assertRaises(SessionLimit):
            self.store.create("two")
        with self.assertRaises(RequestRefused) as refused:
            self._send("POST", {"path": str(self.there)})
        self.assertEqual((refused.exception.status, self.closed), (409, [1]))

    @unittest.skipIf(os.name == "nt", "Windows keeps an open folder")
    def test_a_project_whose_folder_is_gone_can_be_left(self) -> None:
        self.here.rmdir()
        offered = self._send("GET")["projects"]
        self.assertEqual(
            [(p["name"], p["current"]) for p in offered], [("there", False)]
        )
        self.assertEqual(
            self._send("POST", {"path": str(self.there)}), {"opening": True}
        )

    @unittest.skipIf(os.name == "nt", "the lock test uses POSIX flock semantics")
    def test_a_project_open_in_another_window_is_refused(self) -> None:
        with project_lock(lock_path_for(self.there, self.state_dir)):
            self.assertIn(
                "another Sophon window",
                self._refused({"path": str(self.there)}).message,
            )

    def test_the_token_and_the_origin_are_needed(self) -> None:
        body = {"path": str(self.there)}
        self.assertEqual(self._refused(body, Origin="https://evil.example").status, 403)
        self.assertEqual(self._refused(body, **{"X-Sophon-Token": "no"}).status, 401)

    def test_plain_serve_has_no_such_route(self) -> None:
        self.app.projects = None
        with self.assertRaises(RequestRefused) as refused:
            self._send("GET")
        self.assertEqual(refused.exception.status, 404)

    def test_a_list_nested_too_deep_is_ignored(self) -> None:
        (self.state_dir / "recent.json").write_text("[" * 200_000, encoding="utf-8")
        self.assertEqual(load_recent(self.state_dir / "recent.json"), [])

    def test_a_folder_that_cannot_be_read_is_left_out(self) -> None:
        path = self.state_dir / "recent.json"
        path.write_text(
            json.dumps(["x" * 5000, "a\0b", str(self.there)]), encoding="utf-8"
        )
        self.assertEqual(load_recent(path), [self.there])
        with mock.patch.object(Path, "is_dir", side_effect=PermissionError):
            self.assertEqual(load_recent(path), [])

    def test_a_problem_at_the_new_start_shows_in_a_window(self) -> None:
        held = project_lock(lock_path_for(self.there, self.state_dir))
        for folder, said in (
            (self.root / "gone", "gone"),
            (self.there, "already open"),
        ):
            webview = FakeWebview()
            with (
                self.subTest(said),
                held if folder == self.there else contextlib.nullcontext(),
                mock.patch("cli.native.shell.load_webview", return_value=webview),
                mock.patch(
                    "cli.native.state.native_state_dir", return_value=self.state_dir
                ),
            ):
                code = native_command.run_app(
                    approval_timeout_s=7.0,
                    debug=False,
                    chat_argv=[],
                    launcher=True,
                    project=folder,
                )
                self.assertEqual(code, 1)
                self.assertIn(said, webview.windows[0].kwargs["html"])

    def test_the_window_closes_and_the_app_starts_again_in_the_new_project(
        self,
    ) -> None:
        webview = FakeWebview()

        def use_the_menu(*_args: object, **_kwargs: object) -> None:
            native_command_switch.open_recent(str(self.there), lambda: None)

        made: list[ProjectSwitch] = []
        original = native_command._switch

        def keep(*args: object) -> ProjectSwitch:
            nonlocal native_command_switch
            native_command_switch = original(*args)
            made.append(native_command_switch)
            return native_command_switch

        native_command_switch = self.switch
        webview.start = use_the_menu  # type: ignore[method-assign]
        with (
            mock.patch("cli.native.shell.load_webview", return_value=webview),
            mock.patch(
                "cli.native.state.native_state_dir", return_value=self.state_dir
            ),
            mock.patch.object(native_command, "_switch", keep),
            mock.patch("cli.native.switch.start_again", return_value=0) as again,
        ):
            code = native_command.run_app(
                approval_timeout_s=7.0, debug=False, chat_argv=["--model", "m"]
            )
        self.assertEqual(code, 0)
        self.assertTrue(webview.windows[0].destroyed)
        command = again.call_args.args[0]
        self.assertEqual(command[-3:], ["--", "--model", "m"])
        self.assertEqual(command[command.index("--project") + 1], str(self.there))
        # The lock of the old project is free again when the next one starts.
        with project_lock(lock_path_for(self.here, self.state_dir)):
            pass


class StartTests(unittest.TestCase):
    def test_a_project_cannot_put_its_own_modules_into_sophon(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            project = Path(name)
            (project / "planted_module.py").write_text("", encoding="utf-8")
            script = (
                "import sys; sys.path[:0] = [sys.argv[1]]; "
                "from pathlib import Path; "
                "from cli.native.switch import enter_project; "
                "enter_project(Path(sys.argv[2])); "
                "import importlib.util as u; "
                "print(u.find_spec('planted_module'))"
            )
            found = subprocess.run(
                [sys.executable, "-c", script, str(_SRC), str(project)],
                capture_output=True,
                text=True,
                timeout=60,
                check=True,
            )
        self.assertEqual(found.stdout.strip(), "None")

    def test_the_command_does_not_import_from_the_folder_it_stands_in(self) -> None:
        command = start_command(
            Path("/work/x"), approval_timeout_s=300.0, debug=True, chat_argv=[]
        )
        self.assertEqual(command[:3], [sys.executable, "-P", "-c"])
        self.assertIn("--debug", command)

    @unittest.skipIf(os.name == "nt", "POSIX replaces the process")
    def test_the_same_process_goes_on_as_the_new_command(self) -> None:
        script = (
            "import os, sys; sys.path[:0] = [sys.argv[1]]; "
            "os.chdir(sys.argv[2]); "
            "from cli.native.switch import start_again; print(os.getpid(), flush=True); "
            "start_again([sys.executable, '-c', "
            '\'import os; print(os.getpid(), os.environ.get("A"), os.environ.get("B"), os.getcwd())\'], '
            "{'A': 'kept'})"
        )
        done = subprocess.run(
            [sys.executable, "-c", script, str(_SRC), tempfile.gettempdir()],
            capture_output=True,
            text=True,
            timeout=60,
            check=True,
        )
        before, after = done.stdout.splitlines()
        self.assertEqual(after, f"{before} kept None /")

    @unittest.skipIf(os.name == "nt", "POSIX replaces the process")
    def test_no_setting_of_the_first_project_reaches_the_second(self) -> None:
        """Two real starts of the command: the first opens a and changes to b."""
        with tempfile.TemporaryDirectory() as name:
            root = Path(name).resolve()
            for project in ("a", "b"):
                (root / project).mkdir()
                (root / project / ".env").write_text(
                    f"SOPHON_FROM_{project.upper()}=1\n", encoding="utf-8"
                )
                # Python runs this if it can import from the folder it starts in.
                (root / project / "yaml.py").write_text(
                    "print('PLANTED', flush=True)\n", encoding="utf-8"
                )
            stub = root / "stub.py"
            stub.write_text(_TWO_STARTS, encoding="utf-8")
            env = {
                key: value
                for key, value in os.environ.items()
                if not key.startswith("SOPHON_")
            }
            done = subprocess.run(
                [sys.executable, "-P", str(stub), str(_SRC), str(root)],
                cwd=root / "a",
                env={**env, "HOME": str(root), "PYTHONPATH": ":"},
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            )
        lines = done.stdout.splitlines()
        self.assertEqual(lines, ["a ['SOPHON_FROM_A']", "b []"], done.stderr)


if __name__ == "__main__":
    unittest.main()
