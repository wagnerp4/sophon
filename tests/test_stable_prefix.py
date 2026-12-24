"""Stable request prefix: per-turn blocks sit in the last user turn, not in front of history."""

from __future__ import annotations

import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from processing.text.context.builder import build_messages_for_model
from processing.text.retrieval.types import RetrievalResult


def _prefix_bytes(messages: list[dict]) -> bytes:
    """Everything up to the last user turn, serialized the way a backend would see it."""
    return json.dumps(messages[:-1], sort_keys=True, ensure_ascii=False).encode("utf-8")


class StablePrefixTests(unittest.TestCase):
    def setUp(self) -> None:
        env = {k: v for k, v in os.environ.items() if k != "SOPHON_STABLE_PREFIX"}
        patcher = mock.patch.dict(os.environ, env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _build(
        self,
        *,
        memory: str = "remembered fact",
        chunk: str = "retrieved passage",
        turn_context: str | None = None,
        stable_prefix: bool | None = None,
        history: list[dict] | None = None,
    ):
        base = history or [
            {"role": "user", "content": "first question"},
            {"role": "assistant", "content": "first answer"},
            {"role": "user", "content": "second question"},
        ]
        return build_messages_for_model(
            base,
            system_text="SYSTEM",
            rules_block="RULES",
            skills_block="SKILLS",
            memory_turns=[{"role": "user", "content": memory}],
            retrieval=RetrievalResult(chunks=[{"id": "doc.md", "text": chunk}]),
            turn_context=turn_context,
            stable_prefix=stable_prefix,
        )

    def test_prefix_is_byte_identical_when_only_memory_and_retrieval_change(
        self,
    ) -> None:
        first = self._build(memory="old fact A", chunk="passage one").messages
        second = self._build(memory="old fact B", chunk="passage two").messages
        self.assertEqual(_prefix_bytes(first), _prefix_bytes(second))
        self.assertNotEqual(first[-1]["content"], second[-1]["content"])
        self.assertTrue(first[-1]["content"].endswith("\n\nsecond question"))
        self.assertIn("old fact A", first[-1]["content"])
        self.assertIn("passage two", second[-1]["content"])

    def test_prefix_is_system_text_rules_skills_then_history(self) -> None:
        messages = self._build().messages
        self.assertEqual(
            [m["content"] for m in messages[:3]],
            ["SYSTEM", "RULES", "SKILLS"],
        )
        self.assertEqual(
            [m["role"] for m in messages],
            ["system", "system", "system", "user", "assistant", "user"],
        )

    def test_editor_runtime_text_moves_with_the_turn(self) -> None:
        quiet = self._build(turn_context=None).messages
        edited = self._build(turn_context="Open buffer:\nx = 2").messages
        self.assertEqual(_prefix_bytes(quiet), _prefix_bytes(edited))
        self.assertIn("Open buffer:\nx = 2", edited[-1]["content"])

    def test_turn_blocks_keep_their_order_in_the_user_turn(self) -> None:
        built = self._build(turn_context="ctx line")
        content = built.messages[-1]["content"]
        self.assertLess(
            content.index("remembered fact"), content.index("retrieved passage")
        )
        self.assertLess(content.index("retrieved passage"), content.index("ctx line"))
        self.assertEqual(built.injected_blocks[:3], ["rules", "skills", "memory"])
        self.assertTrue(built.memory_used)
        self.assertTrue(built.retrieval_used)

    def test_list_content_gets_a_text_part_in_front(self) -> None:
        history = [
            {"role": "user", "content": "earlier"},
            {
                "role": "user",
                "content": [{"type": "image_url", "image_url": {"url": "data:,"}}],
            },
        ]
        messages = self._build(history=history).messages
        parts = messages[-1]["content"]
        self.assertEqual(parts[0]["type"], "text")
        self.assertIn("remembered fact", parts[0]["text"])
        self.assertEqual(parts[1]["type"], "image_url")

    def test_without_a_user_turn_blocks_stay_system_messages(self) -> None:
        history = [{"role": "assistant", "content": "tail"}]
        messages = self._build(history=history).messages
        self.assertEqual(messages[-1], {"role": "assistant", "content": "tail"})
        self.assertIn("remembered fact", messages[3]["content"])
        self.assertIn("retrieved passage", messages[4]["content"])

    def test_disabled_keeps_the_old_order_and_changing_prefix(self) -> None:
        first = self._build(memory="old fact A", stable_prefix=False)
        second = self._build(memory="old fact B", stable_prefix=False)
        self.assertNotEqual(
            _prefix_bytes(first.messages), _prefix_bytes(second.messages)
        )
        contents = [m["content"] for m in first.messages]
        self.assertEqual(contents[0], "SYSTEM")
        self.assertEqual(contents[1], "RULES")
        self.assertIn("old fact A", contents[2])
        self.assertEqual(contents[3], "SKILLS")
        self.assertIn("retrieved passage", contents[4])
        self.assertEqual(contents[5], "first question")

    def test_env_switch_selects_the_mode(self) -> None:
        with mock.patch.dict(os.environ, {"SOPHON_STABLE_PREFIX": "0"}):
            off = self._build().messages
        self.assertEqual(off[2]["role"], "system")
        self.assertIn("remembered fact", off[2]["content"])
        on = self._build().messages
        self.assertNotIn("remembered fact", on[2]["content"])
        for value in ("off", "false", "NO"):
            with mock.patch.dict(os.environ, {"SOPHON_STABLE_PREFIX": value}):
                self.assertIn("remembered fact", self._build().messages[2]["content"])


if __name__ == "__main__":
    unittest.main()
