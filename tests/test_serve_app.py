"""Serve routes, tested without sockets: sessions, turns, events, approvals, interrupt, limits."""

from __future__ import annotations

import io
import json
import sys
import threading
import unittest
from pathlib import Path
from unittest import mock

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from serve_fakes import ScriptedEngine

from cli.serve.app import EventStream, Reply, ServeApp
from cli.serve.security import TOKEN_HEADER, RequestRefused
from cli.serve.sessions import SessionStore

PORT = 8123
TOKEN = "t" * 40
ORIGIN = f"http://127.0.0.1:{PORT}"


def _headers(**extra: str) -> dict[str, str]:
    base = {"Host": f"127.0.0.1:{PORT}", TOKEN_HEADER: TOKEN}
    base.update(extra)
    return base


def _post_headers(**extra: str) -> dict[str, str]:
    return _headers(Origin=ORIGIN, **{"Content-Type": "application/json"}, **extra)


class ServeAppTests(unittest.TestCase):
    def setUp(self) -> None:
        self.engines: list[ScriptedEngine] = []

        def factory(bus, approvals):
            engine = ScriptedEngine(bus, approvals)
            self.engines.append(engine)
            return engine

        self.store = SessionStore(factory, approval_timeout_s=0.3, max_sessions=2)
        self.app = ServeApp(token=TOKEN, port=PORT, store=self.store)

    def call(self, method, path, body=None, headers=None, query=None):
        raw = b"" if body is None else json.dumps(body).encode("utf-8")
        if headers is None:
            headers = _post_headers() if method == "POST" else _headers()
            if body is not None:
                headers["Content-Length"] = str(len(raw))
        return self.app.handle(method, path, query or {}, headers, io.BytesIO(raw))

    def new_session(self) -> str:
        reply = self.call("POST", "/api/sessions", body={"title": "one"})
        return json.loads(reply.body)["id"]

    def wait_idle(self, session_id: str) -> None:
        session = self.store.get(session_id)
        for _ in range(500):
            if not session.running:
                return
            threading.Event().wait(0.01)
        self.fail("turn did not finish")

    def test_api_needs_the_token(self) -> None:
        with self.assertRaises(RequestRefused) as caught:
            self.call("GET", "/api/sessions", headers={"Host": f"127.0.0.1:{PORT}"})
        self.assertEqual(caught.exception.status, 401)

    def test_dictation_is_behind_the_token_and_shared(self) -> None:
        dictation = mock.Mock()
        dictation.answer.return_value = {"state": "ready"}
        self.app.dictation = dictation
        with self.assertRaises(RequestRefused) as caught:
            self.call("GET", "/api/dictation", headers={"Host": f"127.0.0.1:{PORT}"})
        self.assertEqual((caught.exception.status, dictation.answer.called), (401, False))
        self.assertEqual(json.loads(self.call("GET", "/api/dictation").body), {"state": "ready"})
        self.assertEqual(dictation.answer.call_args.args[:2], ("GET", []))
        other = ServeApp(token=TOKEN, port=PORT, store=self.store)
        self.assertIs(other.dictation, ServeApp(token=TOKEN, port=PORT, store=self.store).dictation)

    def test_host_must_be_loopback(self) -> None:
        with self.assertRaises(RequestRefused) as caught:
            self.call("GET", "/", headers={"Host": "evil.example"})
        self.assertEqual(caught.exception.status, 403)

    def test_post_needs_origin_and_json(self) -> None:
        with self.assertRaises(RequestRefused) as caught:
            self.call(
                "POST",
                "/api/sessions",
                body={},
                headers=_headers(**{"Content-Length": "2"}),
            )
        self.assertEqual(caught.exception.status, 403)

    def test_create_list_and_get_a_session(self) -> None:
        session_id = self.new_session()
        listing = json.loads(self.call("GET", "/api/sessions").body)["sessions"]
        self.assertEqual([s["id"] for s in listing], [session_id])
        self.assertEqual(listing[0]["title"], "one")
        self.assertIs(listing[0]["asking"], False)
        self.assertEqual(listing[0]["question"], "")
        snap = json.loads(self.call("GET", f"/api/sessions/{session_id}/snapshot").body)
        self.assertEqual(snap["facts"]["sandbox_profile"], "full")
        self.assertFalse(snap["session"]["running"])

    def test_session_limit_is_a_conflict(self) -> None:
        self.new_session()
        self.new_session()
        with self.assertRaises(RequestRefused) as caught:
            self.call("POST", "/api/sessions", body={})
        self.assertEqual(caught.exception.status, 409)

    def test_message_starts_a_turn_and_a_second_is_refused_while_busy(self) -> None:
        session_id = self.new_session()
        reply = self.call(
            "POST", f"/api/sessions/{session_id}/messages", body={"text": "hello"}
        )
        self.assertEqual(reply.status, 202)
        self.wait_idle(session_id)
        self.assertEqual(json.loads(reply.body), {"turn": 1})
        self.call("POST", f"/api/sessions/{session_id}/messages", body={"text": "wait"})
        with self.assertRaises(RequestRefused) as caught:
            self.call(
                "POST", f"/api/sessions/{session_id}/messages", body={"text": "again"}
            )
        self.assertEqual(caught.exception.status, 409)
        self.call("POST", f"/api/sessions/{session_id}/interrupt", body={})
        self.wait_idle(session_id)

    def test_the_map_is_read_or_says_why_not(self) -> None:
        from integrations.git_diff import DiffError

        reply = self.call("POST", "/api/sessions", body={})
        path = f"/api/sessions/{json.loads(reply.body)['id']}/map"
        self.engines[0].code_map = lambda: {"files": []}
        self.assertEqual(json.loads(self.call("GET", path).body), {"files": []})
        self.engines[0].impact = lambda source: {"for": source}
        impact = path.replace("/map", "/impact")
        found = self.call("GET", impact, query={"source": ["pr:7"]})
        self.assertEqual(json.loads(found.body), {"for": "pr:7"})
        with self.assertRaises(RequestRefused) as caught:
            self.call("POST", impact, body={})
        self.assertEqual(caught.exception.status, 405)
        self.engines[0].inside = lambda file, source: {"file": file, "for": source}
        inside = path.replace("/map", "/inside")
        found = self.call("GET", inside, query={"path": ["a.py"], "source": ["branch"]})
        self.assertEqual(json.loads(found.body), {"file": "a.py", "for": "branch"})
        self.assertEqual(json.loads(self.call("GET", inside).body), {"file": "", "for": ""})
        with self.assertRaises(RequestRefused) as caught:
            self.call("POST", inside, body={})
        self.assertEqual(caught.exception.status, 405)
        self.engines[0].folders = lambda folder, source: {"at": folder, "for": source}
        folders = path.replace("/map", "/folders")
        found = self.call("GET", folders, query={"path": ["src"], "source": ["branch"]})
        self.assertEqual(json.loads(found.body), {"at": "src", "for": "branch"})
        self.assertEqual(json.loads(self.call("GET", folders).body), {"at": "", "for": ""})
        with self.assertRaises(RequestRefused) as caught:
            self.call("POST", folders, body={})
        self.assertEqual(caught.exception.status, 405)
        self.engines[0].steps = lambda source: {"of": source}
        steps = path.replace("/map", "/steps")
        found = self.call("GET", steps, query={"source": ["branch"]})
        self.assertEqual(json.loads(found.body), {"of": "branch"})
        with self.assertRaises(RequestRefused) as caught:
            self.call("POST", steps, body={})
        self.assertEqual(caught.exception.status, 405)
        self.engines[0].improve = lambda: {"functions": []}
        improve = path.replace("/map", "/improve")
        self.assertEqual(json.loads(self.call("GET", improve).body), {"functions": []})
        with self.assertRaises(RequestRefused) as caught:
            self.call("POST", improve, body={})
        self.assertEqual(caught.exception.status, 405)
        self.engines[0].code_map = mock.Mock(side_effect=DiffError("no git here"))
        for method, status in (("GET", 400), ("POST", 405)):
            with self.subTest(method), self.assertRaises(RequestRefused) as caught:
                self.call(method, path, body={} if method == "POST" else None)
            self.assertEqual(caught.exception.status, status)

    def test_a_review_shows_changes_and_starts_a_turn(self) -> None:
        from integrations.git_diff import DiffError

        reply = self.call("POST", "/api/sessions", body={})  # it takes its name from the first message
        session_id = json.loads(reply.body)["id"]
        engine, path = self.engines[0], f"/api/sessions/{session_id}/review"
        engine.review = lambda source: {"source": source}
        engine.pulls = lambda: [{"number": 1}]
        engine.review_task = lambda source, focus: (f"long {source} {focus}", "Review it")
        ran: list[tuple[str, str]] = []
        engine.run_turn = lambda text, shown="": ran.append((text, shown))
        seen = self.call("GET", path, query={"source": ["pr:1"]})
        self.assertEqual(json.loads(seen.body), {"source": "pr:1"})
        listed = self.call("GET", f"/api/sessions/{session_id}/pulls")
        self.assertEqual(json.loads(listed.body), {"pulls": [{"number": 1}]})
        reply = self.call("POST", path, body={"source": "branch", "focus": "locks"})
        self.assertEqual(reply.status, 202)
        self.wait_idle(session_id)
        self.assertEqual(ran, [("long branch locks", "Review it")])
        listed = json.loads(self.call("GET", "/api/sessions").body)["sessions"]
        self.assertEqual([chat["title"] for chat in listed if chat["id"] == session_id], ["Review it"])

        def refuse(*_args: object) -> None:
            raise DiffError("there are no changes to review")

        engine.review_task = engine.review = refuse
        wrong = (
            ("POST", path, {"source": "changes"}, 400), ("POST", path, {}, 400),
            ("POST", path, {"source": "changes", "focus": 1}, 400), ("GET", path, None, 400),
            ("POST", f"/api/sessions/{session_id}/pulls", {}, 405),
        )  # fmt: skip
        for method, where, body, status in wrong:
            with self.subTest(body=body), self.assertRaises(RequestRefused) as caught:
                self.call(method, where, body=body)
            self.assertEqual(caught.exception.status, status)
        with self.assertRaises(RequestRefused):
            self.call("POST", path, body={"source": "changes"}, headers=_headers())
        self.assertEqual(len(ran), 1)

    def test_message_checks(self) -> None:
        session_id = self.new_session()
        path = f"/api/sessions/{session_id}/messages"
        cases = [
            ({"text": "   "}, 400),
            ({"text": 3}, 400),
            ({"text": "/energy"}, 400),
            ({"text": "x" * 16_001}, 413),
        ]
        for body, status in cases:
            with self.subTest(body=body if len(str(body)) < 40 else "long"):
                with self.assertRaises(RequestRefused) as caught:
                    self.call("POST", path, body=body)
                self.assertEqual(caught.exception.status, status)

    def test_events_stream_request_carries_the_resume_point(self) -> None:
        session_id = self.new_session()
        stream = self.call(
            "GET", f"/api/sessions/{session_id}/events", query={"after": ["4"]}
        )
        self.assertIsInstance(stream, EventStream)
        self.assertEqual(stream.after, 4)
        resumed = self.call(
            "GET",
            f"/api/sessions/{session_id}/events",
            headers=_headers(**{"Last-Event-ID": "9"}),
            query={"after": ["4"]},
        )
        self.assertEqual(resumed.after, 9)
        with self.assertRaises(RequestRefused) as caught:
            self.call(
                "GET",
                f"/api/sessions/{session_id}/events",
                headers=_headers(**{"Last-Event-ID": "nine"}),
            )
        self.assertEqual(caught.exception.status, 400)

    def test_approval_answered_by_id(self) -> None:
        session_id = self.new_session()
        self.call("POST", f"/api/sessions/{session_id}/messages", body={"text": "ask"})
        request_id = self._pending_request_id(session_id)
        listing = json.loads(self.call("GET", "/api/sessions").body)["sessions"]
        self.assertIs(listing[0]["asking"], True)
        [waiting] = self.store.all()[0].approvals.pending_ids()
        self.assertEqual(listing[0]["question"], waiting)
        self.assertIsInstance(
            self.call("POST", f"/api/approval/{request_id}", body={"decision": "once"}),
            Reply,
        )
        self.wait_idle(session_id)
        self.assertEqual(self.engines[0].decisions, [("once", "ui")])

    def test_unknown_or_repeated_approval_id_changes_nothing(self) -> None:
        session_id = self.new_session()
        self.call("POST", f"/api/sessions/{session_id}/messages", body={"text": "ask"})
        request_id = self._pending_request_id(session_id)
        with self.assertRaises(RequestRefused) as unknown:
            self.call(
                "POST", "/api/approval/apr_000000000000", body={"decision": "once"}
            )
        self.assertEqual(unknown.exception.status, 404)
        self.call("POST", f"/api/approval/{request_id}", body={"decision": "deny"})
        with self.assertRaises(RequestRefused) as repeated:
            self.call("POST", f"/api/approval/{request_id}", body={"decision": "once"})
        self.assertEqual(repeated.exception.status, 404)
        self.wait_idle(session_id)
        self.assertEqual(self.engines[0].decisions, [("deny", "ui")])

    def test_unanswered_approval_times_out_as_a_deny(self) -> None:
        session_id = self.new_session()
        self.call("POST", f"/api/sessions/{session_id}/messages", body={"text": "ask"})
        self.wait_idle(session_id)
        self.assertEqual(self.engines[0].decisions, [("timeout", "timeout")])

    def test_bad_approval_decisions_are_refused(self) -> None:
        session_id = self.new_session()
        self.call("POST", f"/api/sessions/{session_id}/messages", body={"text": "ask"})
        request_id = self._pending_request_id(session_id)
        for body in ({"decision": "always"}, {}):
            with self.subTest(body=body):
                with self.assertRaises(RequestRefused) as caught:
                    self.call("POST", f"/api/approval/{request_id}", body=body)
                self.assertEqual(caught.exception.status, 400)
        self.wait_idle(session_id)

    def test_interrupt_stops_a_running_turn(self) -> None:
        session_id = self.new_session()
        self.call("POST", f"/api/sessions/{session_id}/messages", body={"text": "wait"})
        reply = self.call("POST", f"/api/sessions/{session_id}/interrupt", body={})
        self.assertEqual(json.loads(reply.body), {"running": True})
        self.wait_idle(session_id)
        last = self.store.get(session_id).bus.latest("run.end")
        self.assertEqual(last["data"]["status"], "cancelled")

    def test_unknown_routes_and_methods(self) -> None:
        session_id = self.new_session()
        cases = [
            ("GET", "/api/nothing", 404),
            ("GET", "/api/sessions/ses_missing/snapshot", 404),
            ("DELETE", f"/api/sessions/{session_id}", 405),
            ("GET", f"/api/sessions/{session_id}/messages", 405),
        ]
        for method, path, status in cases:
            with self.subTest(path=path, method=method):
                with self.assertRaises(RequestRefused) as caught:
                    self.call(method, path)
                self.assertEqual(caught.exception.status, status)

    def test_static_index_needs_only_the_loopback_host(self) -> None:
        reply = self.app.handle(
            "GET", "/", {}, {"Host": f"127.0.0.1:{PORT}"}, io.BytesIO()
        )
        self.assertEqual(reply.status, 200)
        self.assertIn(b"<title>Sophon</title>", reply.body)
        for path in ("/index.html", "/../secrets", "/static/index.html", "/app.js"):
            with self.subTest(path=path):
                with self.assertRaises(RequestRefused) as caught:
                    self.app.handle(
                        "GET", path, {}, {"Host": f"127.0.0.1:{PORT}"}, io.BytesIO()
                    )
                self.assertEqual(caught.exception.status, 404)

    def _pending_request_id(self, session_id: str) -> str:
        session = self.store.get(session_id)
        for _ in range(500):
            ids = session.approvals.pending_ids()
            if ids:
                return ids[0]
            threading.Event().wait(0.01)
        self.fail("no approval was opened")


if __name__ == "__main__":
    unittest.main()
