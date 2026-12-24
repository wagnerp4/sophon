"""Scripted OpenAI-compatible server for a dry run: one shell_exec call, then a final answer.

Not a model: it proves the plumbing (install, run, logs, token reporting) without any model or
paid API. Serves GET /v1/models and POST /v1/chat/completions on FAKE_PORT (default 18111) and
appends each request to FAKE_LOG. Run it with: python3 -I scripts/fake_openai.py
"""

import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

LOG = os.environ.get("FAKE_LOG", "fake_requests.jsonl")  # one JSON line per request


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):  # keep stdout quiet
        pass

    def _send(self, payload):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.rstrip("/").endswith("/models"):
            self._send(
                {"object": "list", "data": [{"id": "fake-model", "object": "model"}]}
            )
        else:
            self.send_error(404)

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length).decode("utf-8")
        request = json.loads(raw)
        messages = request.get("messages", [])
        with open(LOG, "a", encoding="utf-8") as handle:
            handle.write(
                json.dumps({"path": self.path, "n_messages": len(messages)}) + "\n"
            )
        tool_results = [m for m in messages if m.get("role") == "tool"]
        usage = {"prompt_tokens": max(1, len(raw) // 4), "completion_tokens": 21}
        if not tool_results:
            message = {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "call_1",
                        "type": "function",
                        "function": {
                            "name": "shell_exec",
                            "arguments": json.dumps(
                                {"command": "pwd && ls -1 | head -3"}
                            ),
                        },
                    }
                ],
            }
            finish = "tool_calls"
        else:
            message = {"role": "assistant", "content": "dry run complete"}
            finish = "stop"
        self._send(
            {
                "id": "chatcmpl-dry",
                "object": "chat.completion",
                "model": "fake-model",
                "choices": [{"index": 0, "message": message, "finish_reason": finish}],
                "usage": usage,
            }
        )


if __name__ == "__main__":
    port = int(os.environ.get("FAKE_PORT", "18111"))
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()
