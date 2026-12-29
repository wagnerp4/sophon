from __future__ import annotations

import importlib.util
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
from processing.vision import images

_CALL = {
    "id": "c1",
    "type": "function",
    "function": {"name": "vm_screenshot", "arguments": "{}"},
}


def _png_1x1() -> bytes:
    import struct
    import zlib

    def chunk(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    header = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    pixels = zlib.compress(b"\x00\xff\x00\x00")
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", pixels)
        + chunk(b"IEND", b"")
    )


class ImageRoutingTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.shot = str(Path(folder.name) / "desk.png")
        Path(self.shot).write_bytes(b"\x89PNG\r\n\x1a\n")
        from processing.vision.images import attach

        self.assertEqual(attach(self.shot), "")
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

    @unittest.skipUnless(importlib.util.find_spec("PIL"), "needs Pillow")
    def test_a_template_gets_mappings_and_image_parts(self) -> None:
        from processing.vision.images import attach

        Path(self.shot).write_bytes(_png_1x1())
        self.assertEqual(attach(self.shot), "")
        out = hf_messages.template_messages(self.turn)
        self.assertEqual(out[1]["tool_calls"][0]["function"]["arguments"], {})
        text, image = out[2]["content"]
        self.assertEqual(text, {"type": "text", "text": "screenshot 1x1"})
        # A decoded picture, not a string transformers would first try as a file name.
        self.assertEqual(
            (sorted(image), image["image"].size), (["image", "type"], (1, 1))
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

    def test_a_reply_of_only_tool_calls_has_no_text(self) -> None:
        from backend.hf.tool_parse import parsed_to_display_text

        self.assertEqual(
            parsed_to_display_text({"role": "assistant", "tool_calls": [_CALL]}), ""
        )
        self.assertEqual(
            parsed_to_display_text({"content": "hi", "tool_calls": [_CALL]}), "hi"
        )
        self.assertEqual(parsed_to_display_text({"other": 1}), "{'other': 1}")
        self.assertEqual(parsed_to_display_text("plain"), "plain")

    def test_quantization_skips_are_full_module_paths(self) -> None:
        from backend.hf.const import QUANTIZATION_SKIPS

        # The quantizer matches from the start of a module's path: "embed_vision" alone skips nothing.
        for names in QUANTIZATION_SKIPS.values():
            self.assertTrue(
                all(name == "lm_head" or name.startswith("model.") for name in names),
                names,
            )
        self.assertIn("model.embed_vision", QUANTIZATION_SKIPS["gemma4_unified"])
        self.assertIn("lm_head", QUANTIZATION_SKIPS["gemma4_unified"])

    def test_servers_get_the_image_after_the_tool_results(self) -> None:
        out = agent_runtime.messages_for_server(
            self.turn + [{"role": "user", "content": "and this", "images": [self.shot]}]
        )
        self.assertEqual(
            [m["role"] for m in out], ["user", "assistant", "tool", "user", "user"]
        )
        self.assertEqual(out[2]["content"], "screenshot 1x1")
        self.assertEqual(
            [part["type"] for part in out[3]["content"]], ["image_url", "text"]
        )
        self.assertEqual(out[4]["content"][1], {"type": "text", "text": "and this"})

    def test_anthropic_puts_results_and_image_in_one_user_turn(self) -> None:
        from backend.anthropic.backend import openai_messages_to_anthropic

        _system, out = openai_messages_to_anthropic(
            agent_runtime.messages_for_server(self.turn)
        )
        self.assertEqual([m["role"] for m in out], ["user", "assistant", "user"])
        self.assertEqual(
            [block["type"] for block in out[2]["content"]],
            ["tool_result", "image", "text"],
        )
        self.assertEqual(
            out[2]["content"][1]["source"],
            {"type": "base64", "media_type": "image/png", "data": "iVBORw0KGgo="},
        )
        self.assertEqual(out[0]["content"], "look at the desktop")

    def test_ollama_gets_base64_next_to_the_text(self) -> None:
        from backend.ollama.backend import _native_messages

        out = _native_messages(agent_runtime.messages_for_server(self.turn))
        self.assertEqual(
            out[3],
            {
                "role": "user",
                "content": "What the tool results above show.",
                "images": ["iVBORw0KGgo="],
            },
        )
        self.assertIs(out[0], out[0])
        self.assertEqual(out[2]["content"], "screenshot 1x1")

    def test_the_setting_decides_what_goes_out(self) -> None:
        state = SimpleNamespace(backend_id="lmstudio", vision="")
        self.assertFalse(agent_runtime.vision_on(state))
        self.assertIn(
            "this model does not take images",
            agent_runtime.prepare_images(state, self.turn)[2]["content"],
        )
        state.vision = "on"
        self.assertEqual(
            agent_runtime.prepare_images(state, self.turn)[2]["images"], [self.shot]
        )
        with mock.patch.dict(os.environ, {"SOPHON_VISION": "off"}):
            self.assertTrue(
                agent_runtime.vision_on(state)
            )  # /vision wins over the environment
            self.assertFalse(
                agent_runtime.vision_on(
                    SimpleNamespace(backend_id="anthropic", vision="")
                )
            )
        plain = [{"role": "user", "content": "hi"}]
        self.assertIs(agent_runtime.prepare_images(state, plain), plain)

    def test_the_tool_loop_attaches_what_a_tool_shows(self) -> None:
        state = SimpleNamespace(
            backend_id="anthropic",
            vision="",
            tool_images=[],
            quiet=True,
            tool_max_rounds=None,
        )
        seen: list[list[dict]] = []

        def complete(
            _state: object, messages: list[dict], _tools: object
        ) -> SimpleNamespace:
            seen.append(messages)
            calls = (
                [SimpleNamespace(id="c1", name="vm_screenshot", arguments={})]
                if len(seen) == 1
                else []
            )
            return SimpleNamespace(text="done", tool_calls=calls)

        def execute(run_state: SimpleNamespace, _call: object) -> str:
            run_state.tool_images = [self.shot]
            return "screenshot 1x1"

        outcome = agent_runtime.run_tool_loop(
            state,
            self.turn[:1],
            tools=[{}],
            execute_tool=execute,
            complete_turn=complete,
        )
        self.assertEqual(outcome.working[-1]["images"], [self.shot])
        self.assertEqual(seen[1][-1]["content"], "screenshot 1x1")
        self.assertEqual(state.tool_images, [])

    def test_all_attached_images_stay_when_the_loop_writes_a_message(self) -> None:
        """A reply that was cut off goes on after a user message of the loop's own."""
        state = SimpleNamespace(
            backend_id="anthropic", vision="", tool_images=[], quiet=True, tool_max_rounds=None
        )
        shots = []
        for number in range(5):
            path = Path(self.shot).with_name(f"many{number}.png")
            path.write_bytes(Path(self.shot).read_bytes())
            self.assertEqual(images.attach(path), "")
            shots.append(str(path))
        counts: list[int] = []

        def complete(run_state: object, messages: list[dict], _tools: object) -> SimpleNamespace:
            sent = agent_runtime.prepare_images(run_state, messages)
            counts.append(sum(len(images.message_images(m)) for m in sent))
            reason = "length" if len(counts) == 1 else "stop"
            return SimpleNamespace(text="part", tool_calls=[], finish_reason=reason)

        outcome = agent_runtime.run_tool_loop(
            state,
            [{"role": "user", "content": "compare", "images": shots}],
            tools=[{}],
            execute_tool=lambda *_: "",
            complete_turn=complete,
        )
        self.assertEqual(counts, [5, 5])
        self.assertEqual([m["role"] for m in outcome.working].count("user"), 2)

    def test_a_leftover_tool_image_does_not_join_the_next_result(self) -> None:
        state = SimpleNamespace(
            backend_id="anthropic",
            vision="",
            tool_images=[
                self.shot
            ],  # left by a tool that raised, or by code outside the loop
            quiet=True,
            tool_max_rounds=None,
        )
        rounds: list[int] = []

        def complete(
            _state: object, _messages: list, _tools: object
        ) -> SimpleNamespace:
            rounds.append(1)
            calls = [SimpleNamespace(id="c1", name="shell_ls", arguments={})]
            return SimpleNamespace(
                text="", tool_calls=calls if len(rounds) == 1 else []
            )

        outcome = agent_runtime.run_tool_loop(
            state,
            self.turn[:1],
            tools=[{}],
            execute_tool=lambda _state, _call: "a.txt",
            complete_turn=complete,
        )
        self.assertNotIn("images", outcome.working[-1])

    def test_anthropic_never_gets_an_empty_user_turn(self) -> None:
        from backend.anthropic.backend import _user_content

        self.assertEqual(_user_content([{"type": "text", "text": " "}]), "(no text)")
        with mock.patch.dict(os.environ, {"SOPHON_IMAGE_TOKENS": "\u00b2"}):
            self.assertEqual(hf_messages.image_token_budget(), 560)

    def test_a_failed_turn_gives_its_images_back(self) -> None:
        from cli.vision_commands import drop_failed_turn

        state = SimpleNamespace(
            messages=[{"role": "user", "content": "look", "images": [self.shot]}],
            pending_images=[],
        )
        said: list[str] = []
        drop_failed_turn(state, said.append)
        self.assertEqual((state.messages, state.pending_images), ([], [self.shot]))
        self.assertIn("desk.png", said[0])
        drop_failed_turn(state, said.append)  # nothing left to drop
        self.assertEqual(len(said), 1)

    def test_reset_and_clear_drop_pending_images(self) -> None:
        try:
            from cli import chat
        except ImportError as exc:  # the light CI has no torch or textual
            self.skipTest(f"cli.chat needs {exc.name}")

        for command in (chat._cmd_reset, chat._cmd_clear, chat._cmd_system):
            state = SimpleNamespace(
                messages=[],
                system_text="",
                pending_images=[self.shot],
                memory_layer=None,
                memory_scope=None,
                _last_persisted_user_obj_id=0,
            )
            with (
                mock.patch.object(chat, "_wipe_transcript_ui"),
                mock.patch.object(chat, "_emit"),
            ):
                command(state, "clear" if command is chat._cmd_system else "")
            self.assertEqual(state.pending_images, [], command.__name__)

    def test_a_tool_image_is_pinned_when_the_tool_leaves_it(self) -> None:
        fresh = Path(self.shot).with_name("fresh.png")
        fresh.write_bytes(b"\x89PNG\r\n\x1a\nfresh")  # never attached by /image
        state = SimpleNamespace(
            backend_id="anthropic",
            vision="",
            tool_images=[],
            quiet=True,
            tool_max_rounds=None,
        )
        rounds: list[list[dict]] = []

        def complete(_state: object, messages: list, _tools: object) -> SimpleNamespace:
            rounds.append(messages)
            calls = [SimpleNamespace(id="c1", name="shot", arguments={})]
            return SimpleNamespace(
                text="", tool_calls=calls if len(rounds) == 1 else []
            )

        def execute(run_state: SimpleNamespace, _call: object) -> str:
            run_state.tool_images = [str(fresh), str(fresh.with_name("absent.png")), None]
            return "shown"

        outcome = agent_runtime.run_tool_loop(
            state,
            self.turn[:1],
            tools=[{}],
            execute_tool=execute,
            complete_turn=complete,
        )
        self.assertEqual(outcome.working[-1]["images"], [str(fresh)])
        self.assertRegex(outcome.working[-1]["content"], r"\(image not attached: .*absent\.png")
        self.assertIn("(image not attached: None:", outcome.working[-1]["content"])  # no TypeError
        sent = agent_runtime.prepare_images(state, outcome.working)
        self.assertEqual(sent[-1]["images"], [str(fresh)])

    def test_an_image_that_cannot_be_checked_does_not_end_the_turn(self) -> None:
        state = SimpleNamespace(backend_id="anthropic", vision="", tool_images=[], quiet=True, tool_max_rounds=None)
        rounds: list[int] = []

        def complete(_state: object, _messages: list, _tools: object) -> SimpleNamespace:
            rounds.append(1)
            calls = [SimpleNamespace(id="c1", name="shot", arguments={})]
            return SimpleNamespace(text="done", tool_calls=calls if len(rounds) == 1 else [])

        def execute(run_state: SimpleNamespace, _call: object) -> str:
            run_state.tool_images = [self.shot]
            return "shown"

        refused = PermissionError(13, "Permission denied")
        with mock.patch("processing.vision.images.attach", side_effect=refused):
            outcome = agent_runtime.run_tool_loop(
                state, self.turn[:1], tools=[{}], execute_tool=execute, complete_turn=complete
            )
        self.assertNotIn("images", outcome.working[-1])
        self.assertIn("Permission denied", outcome.working[-1]["content"])
        self.assertEqual((len(rounds), state.tool_images), (2, []))

    def test_vision_auto_and_repeated_images(self) -> None:
        from cli.vision_commands import handle_image, handle_vision

        state = SimpleNamespace(
            backend_id="anthropic",
            vision="",
            pending_images=[],
            project_root=str(Path(self.shot).parent),
        )
        said: list[str] = []
        with mock.patch.dict(os.environ, {"SOPHON_VISION": "off"}):
            handle_vision(state, "auto", said.append)
            self.assertTrue(agent_runtime.vision_on(state), said)
        handle_image(state, self.shot, said.append)
        handle_image(state, self.shot, said.append)
        self.assertEqual(state.pending_images, [str(Path(self.shot).resolve())])

    @unittest.skipUnless(
        importlib.util.find_spec("torch"), "backend.hf.backend needs torch"
    )
    def test_mlx_takes_no_images_and_vision_says_why(self) -> None:
        from backend.hf.backend import model_takes_images
        from cli.vision_commands import handle_vision

        gemma = SimpleNamespace(config=SimpleNamespace(model_type="gemma4"))
        self.assertTrue(model_takes_images(gemma))
        mlx = SimpleNamespace(config=gemma.config, engine="mlx")
        self.assertFalse(model_takes_images(mlx))
        state = SimpleNamespace(backend_id="hf", model=mlx, vision="")
        said: list[str] = []
        handle_vision(state, "on", said.append)
        self.assertIn("not sent to hf", said[0])
        self.assertIn("SOPHON_HF_ENGINE=torch", said[1])

    def test_image_command_never_ends_the_session(self) -> None:
        from cli.vision_commands import handle_image, user_message

        state = SimpleNamespace(
            pending_images=[], project_root=str(Path(self.shot).parent)
        )
        said: list[str] = []
        for arg in (
            "what's up.png",
            "~nosuchuser_x/a.png",
            "x" * 5000 + ".png",
            self.shot,
        ):
            handle_image(state, arg, said.append)
        self.assertEqual(state.pending_images, [str(Path(self.shot).resolve())])
        self.assertEqual(sum(line.startswith("error: ") for line in said), 3)
        message = user_message(state, "look")
        self.assertEqual(message["images"], [str(Path(self.shot).resolve())])
        self.assertEqual(state.pending_images, [])
        self.assertNotIn("images", user_message(state, "again"))


if __name__ == "__main__":
    unittest.main()
