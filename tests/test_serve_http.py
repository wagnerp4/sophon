"""The serve socket layer, end to end on 127.0.0.1 with a scripted engine: auth, headers, SSE, caps."""

from __future__ import annotations

import http.client
import json
import socket
import sys
import threading
import unittest
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from serve_fakes import ScriptedEngine

from cli.serve.app import ServeApp
from cli.serve.http import CONTENT_SECURITY_POLICY, ServeHTTPServer
from cli.serve.security import MAX_BODY_BYTES, TOKEN_HEADER, new_token
from cli.serve.sessions import SessionStore

TOKEN = new_token()


class WaitingTests(unittest.TestCase):
    def test_a_page_can_ask_for_all_its_files_at_once(self) -> None:
        """Nobody answers yet, as when the server is busy for a moment."""
        server = ServeHTTPServer(0)
        self.addCleanup(server.server_close)
        for _ in range(60):
            waiting = socket.create_connection(("127.0.0.1", server.port), timeout=1)
            self.addCleanup(waiting.close)


class ServeHttpTests(unittest.TestCase):
    def setUp(self) -> None:
        self.engines: list[ScriptedEngine] = []

        def factory(bus, approvals):
            engine = ScriptedEngine(bus, approvals)
            self.engines.append(engine)
            return engine

        self.store = SessionStore(factory, approval_timeout_s=0.4)
        self.server = ServeHTTPServer(0)
        self.port = self.server.port
        self.server.app = ServeApp(token=TOKEN, port=self.port, store=self.store)
        self.thread = threading.Thread(
            target=self.server.serve_forever,
            kwargs={"poll_interval": 0.05},
            daemon=True,
        )
        self.thread.start()

    def tearDown(self) -> None:
        self.store.close()
        self.server.shutdown()
        self.server.server_close()

    # --- helpers -------------------------------------------------------------------------

    def request(self, method, path, *, body=None, headers=None, host=None, raw=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.putrequest(method, path, skip_host=host is not None)
        if host is not None:
            conn.putheader("Host", host)
        else:
            conn.putheader("Host", f"127.0.0.1:{self.port}")
        all_headers = {TOKEN_HEADER: TOKEN}
        if method == "POST":
            all_headers["Origin"] = f"http://127.0.0.1:{self.port}"
            all_headers["Content-Type"] = "application/json"
        all_headers.update(headers or {})
        payload = (
            raw
            if raw is not None
            else (None if body is None else json.dumps(body).encode())
        )
        if payload is not None:
            all_headers["Content-Length"] = str(len(payload))
        for name, value in all_headers.items():
            conn.putheader(name, value)
        conn.endheaders()
        if payload is not None:
            conn.send(payload)
        response = conn.getresponse()
        return conn, response

    def call(self, method, path, **kwargs):
        conn, response = self.request(method, path, **kwargs)
        data = response.read()
        conn.close()
        return response.status, response, data

    def create_session(self) -> str:
        status, _, data = self.call("POST", "/api/sessions", body={"title": "t"})
        self.assertEqual(status, 201)
        return json.loads(data)["id"]

    def open_stream(self, session_id: str, *, after: int = 0, headers=None):
        conn, response = self.request(
            "GET", f"/api/sessions/{session_id}/events?after={after}", headers=headers
        )
        self.assertEqual(response.status, 200)
        return conn, response

    def read_events(self, response, *, until: str, limit: int = 200) -> list[dict]:
        """Read SSE frames until one of type until arrives. Pings are skipped."""
        events: list[dict] = []
        frame: dict = {}
        for _ in range(limit * 10):
            raw = response.readline()
            if not raw:
                break
            line = raw.decode("utf-8").rstrip("\n")
            if line == "":
                if "event" in frame:
                    frame["data"] = json.loads(frame.get("data", "null"))
                    events.append(frame)
                    if frame["event"] == until:
                        return events
                frame = {}
            elif line.startswith(":"):
                continue
            else:
                name, _, value = line.partition(": ")
                frame[name] = value
        self.fail(f"no {until} event; saw {[e['event'] for e in events]}")

    # --- auth and headers ------------------------------------------------------------------

    def test_api_without_the_token_is_401(self) -> None:
        conn, response = self.request(
            "GET", "/api/sessions", headers={TOKEN_HEADER: ""}
        )
        self.assertEqual(response.status, 401)
        conn.close()

    def test_a_foreign_host_is_refused_even_for_the_page(self) -> None:
        conn, response = self.request("GET", "/", host="evil.example:80")
        self.assertEqual(response.status, 403)
        conn.close()

    def test_a_foreign_origin_cannot_post(self) -> None:
        status, _, _ = self.call(
            "POST",
            "/api/sessions",
            body={},
            headers={"Origin": "http://attacker.example"},
        )
        self.assertEqual(status, 403)

    def test_a_form_post_is_refused(self) -> None:
        status, _, _ = self.call(
            "POST",
            "/api/sessions",
            raw=b"title=x",
            headers={"Content-Type": "text/plain"},
        )
        self.assertEqual(status, 415)

    def test_replies_carry_the_strict_policy_and_no_cors(self) -> None:
        status, response, data = self.call("GET", "/")
        self.assertEqual(status, 200)
        self.assertEqual(
            response.getheader("Content-Security-Policy"), CONTENT_SECURITY_POLICY
        )
        self.assertIsNone(response.getheader("Access-Control-Allow-Origin"))
        self.assertIn("text/html", response.getheader("Content-Type"))
        self.assertIn(b"<title>Sophon</title>", data)

    # --- bodies and static files ------------------------------------------------------------

    def test_an_oversized_body_is_413(self) -> None:
        big = b'{"text":"' + b"x" * (MAX_BODY_BYTES + 10) + b'"}'
        session_id = self.create_session()
        status, _, _ = self.call(
            "POST", f"/api/sessions/{session_id}/messages", raw=big
        )
        self.assertEqual(status, 413)

    def test_a_bad_json_body_is_400_not_a_crash(self) -> None:
        status, _, data = self.call("POST", "/api/sessions", raw=b"{nope")
        self.assertEqual(status, 400)
        self.assertIn("error", json.loads(data))

    def test_only_listed_static_files_are_served(self) -> None:
        for path in (
            "/index.html",
            "/app.js",
            "/../serve_fakes.py",
            "/static/index.html",
        ):
            with self.subTest(path=path):
                status, _, _ = self.call("GET", path)
                self.assertEqual(status, 404)

    # --- events, resume and approvals -------------------------------------------------------

    def test_stream_delivers_events_in_order_and_resumes_after_an_id(self) -> None:
        session_id = self.create_session()
        status, _, _ = self.call(
            "POST", f"/api/sessions/{session_id}/messages", body={"text": "hello"}
        )
        self.assertEqual(status, 202)
        conn, response = self.open_stream(session_id, after=0)
        events = self.read_events(response, until="run.end")
        conn.close()
        self.assertEqual(
            [e["event"] for e in events], ["turn.start", "model.response", "run.end"]
        )
        ids = [int(e["id"]) for e in events]
        self.assertEqual(ids, sorted(ids))
        self.assertEqual(len(set(ids)), len(ids))

        conn, response = self.open_stream(
            session_id, headers={"Last-Event-ID": str(ids[0])}
        )
        resumed = self.read_events(response, until="run.end")
        conn.close()
        self.assertEqual([e["event"] for e in resumed], ["model.response", "run.end"])

    def test_a_reply_in_progress_is_sent_without_an_id(self) -> None:
        session = self.store.create()
        session.bus.publish({"seq": 1, "type": "model.request", "span_id": "m", "data": {}})
        for text in ("one", "one two"):
            session.bus.publish_live(
                {"type": "model.partial", "span_id": "m", "data": {"text": text}}
            )
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        self.addCleanup(conn.close)
        conn.request("GET", f"/api/sessions/{session.session_id}/events", headers={TOKEN_HEADER: TOKEN})
        response = conn.getresponse()

        def frame() -> str:
            lines = []
            while line := response.fp.readline().decode().strip():
                lines.append(line)
            return "\n".join(lines)

        self.assertTrue(frame().startswith("id: 1\nevent: model.request"))
        partial = frame()
        self.assertTrue(partial.startswith("event: model.partial\ndata: "))
        self.assertIn('"text":"one two"', partial)
        session.bus.publish({"seq": 2, "type": "model.response", "span_id": "m", "data": {}})
        self.assertTrue(frame().startswith("id: 2\n"))

    def test_approval_answered_over_http_reaches_the_turn(self) -> None:
        session_id = self.create_session()
        self.call("POST", f"/api/sessions/{session_id}/messages", body={"text": "ask"})
        conn, response = self.open_stream(session_id)
        request_event = self.read_events(response, until="approval.request")[-1]
        request_id = request_event["data"]["data"]["request_id"]
        status, _, _ = self.call(
            "POST", f"/api/approval/{request_id}", body={"decision": "once"}
        )
        self.assertEqual(status, 200)
        rest = self.read_events(response, until="run.end")
        conn.close()
        decided = [e for e in rest if e["event"] == "approval.decision"]
        self.assertEqual(decided[0]["data"]["data"]["decision"], "once")
        self.assertEqual(self.engines[0].decisions, [("once", "ui")])

    def test_an_unknown_approval_id_is_404_and_changes_nothing(self) -> None:
        session_id = self.create_session()
        self.call("POST", f"/api/sessions/{session_id}/messages", body={"text": "ask"})
        status, _, _ = self.call(
            "POST", "/api/approval/apr_000000000000", body={"decision": "once"}
        )
        self.assertEqual(status, 404)
        conn, response = self.open_stream(session_id)
        events = self.read_events(response, until="run.end")
        conn.close()
        self.assertEqual(events[-1]["data"]["data"]["status"], "error")
        self.assertEqual(self.engines[0].decisions, [("timeout", "timeout")])

    def test_unanswered_approval_times_out_over_http(self) -> None:
        session_id = self.create_session()
        self.call("POST", f"/api/sessions/{session_id}/messages", body={"text": "ask"})
        conn, response = self.open_stream(session_id)
        events = self.read_events(response, until="approval.decision")
        conn.close()
        decision = events[-1]["data"]["data"]
        self.assertEqual(
            (decision["decision"], decision["source"]), ("timeout", "timeout")
        )

    def test_interrupt_over_http_ends_the_run_as_cancelled(self) -> None:
        session_id = self.create_session()
        self.call("POST", f"/api/sessions/{session_id}/messages", body={"text": "wait"})
        status, _, data = self.call(
            "POST", f"/api/sessions/{session_id}/interrupt", body={}
        )
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(data), {"running": True})
        conn, response = self.open_stream(session_id)
        events = self.read_events(response, until="run.end")
        conn.close()
        self.assertEqual(events[-1]["data"]["data"]["status"], "cancelled")


if __name__ == "__main__":
    unittest.main()
