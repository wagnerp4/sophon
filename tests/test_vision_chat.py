from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from backend.hf import messages as hf_messages
from cli import agent_runtime

_CALL = {
    "id": "c1",
    "type": "function",
    "function": {"name": "vm_screenshot", "arguments": "{}"},
}


class ImageRoutingTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.shot = str(Path(folder.name) / "desk.png")
        Path(self.shot).write_bytes(b"\x89PNG")
        self.turn = [
            {"role": "user", "content": "look at the desktop"},
            {"role": "assistant", "content": None, "tool_calls": [_CALL]},
            {
                "role": "tool",
                "tool_call_id": "c1",
                "name": "vm_screenshot",
                "content": "screenshot 1x1",
                "images": [self.shot],
            },
        ]

    def test_a_template_gets_mappings_and_image_parts(self) -> None:
        out = hf_messages.template_messages(self.turn)
        self.assertEqual(out[1]["tool_calls"][0]["function"]["arguments"], {})
        self.assertEqual(
            out[2]["content"],
            [
                {"type": "text", "text": "screenshot 1x1"},
                {"type": "image", "path": self.shot},
            ],
        )
        self.assertNotIn("images", out[2])
        self.assertEqual(
            self.turn[1]["tool_calls"][0]["function"]["arguments"], "{}"
        )  # the loop's copy is untouched
        odd = [
            {
                "role": "assistant",
                "tool_calls": [
                    {"function": {"name": "x", "arguments": '{"a": 1}'}},
                    {"function": {"name": "y", "arguments": "not json"}},
                    "junk",
                ],
            }
        ]
        calls = hf_messages.template_messages(odd)[0]["tool_calls"]
        self.assertEqual(
            [
                calls[0]["function"]["arguments"],
                calls[1]["function"]["arguments"],
                calls[2],
            ],
            [{"a": 1}, {}, "junk"],
        )

    def test_image_token_budget(self) -> None:
        processor = SimpleNamespace(
            image_processor=SimpleNamespace(max_soft_tokens=280)
        )
        for raw, expected in (("1120", 1120), ("300", 560), ("", 560)):
            with mock.patch.dict(os.environ, {"SOPHON_IMAGE_TOKENS": raw}):
                hf_messages.apply_image_budget(processor)
            self.assertEqual(processor.image_processor.max_soft_tokens, expected)
        hf_messages.apply_image_budget(
            SimpleNamespace()
        )  # a text-only processor has no budget to set


if __name__ == "__main__":
    unittest.main()
