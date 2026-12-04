from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

try:
    import torch
except ImportError:  # the light CI runs without torch
    raise unittest.SkipTest("needs torch") from None

from backend.hf import mlx_engine
from backend.hf.mlx_engine import MlxCausalLM, engine_for, mlx_dir, sampling


class EngineChoiceTests(unittest.TestCase):
    def test_mlx_only_with_a_conversion_on_apple_silicon(self) -> None:
        model = Path(tempfile.mkdtemp()) / "google-gemma-4-12b-it"
        model.mkdir()
        with mock.patch.object(mlx_engine, "mlx_supported", return_value=True):
            self.assertEqual(engine_for(str(model)), "torch")
            mlx_dir(str(model)).mkdir()
            (mlx_dir(str(model)) / "config.json").write_text("{}", encoding="utf-8")
            self.assertEqual(engine_for(str(model)), "mlx")
            with mock.patch.dict("os.environ", {"SOPHON_HF_ENGINE": "torch"}):
                self.assertEqual(engine_for(str(model)), "torch")
        with mock.patch.object(mlx_engine, "mlx_supported", return_value=False):
            self.assertEqual(engine_for(str(model)), "torch")
        self.assertEqual(
            mlx_dir(str(model) + "/").name, "google-gemma-4-12b-it-mlx-4bit"
        )

    def test_the_conversion_folder_loads_from_its_hf_folder(self) -> None:
        # /model on models/<name>-mlx-4bit failed: the processor looked for its files there.
        model = Path(tempfile.mkdtemp()) / "google-gemma-4-12b-it"
        conversion = mlx_dir(str(model))
        self.assertEqual(mlx_engine.source_dir(str(model)), str(model))
        with self.assertRaisesRegex(
            FileNotFoundError, "needs its HF folder next to it"
        ):
            mlx_engine.source_dir(str(conversion))
        model.mkdir()
        (model / "config.json").write_text("{}", encoding="utf-8")
        self.assertEqual(mlx_engine.source_dir(str(conversion) + "/"), str(model))


class ModelCommandTests(unittest.TestCase):
    def test_model_on_a_conversion_checks_before_unloading_and_loads_the_hf_folder(
        self,
    ) -> None:
        from cli import chat

        model = Path(tempfile.mkdtemp()) / "google-gemma-4-12b-it"
        conversion = mlx_dir(str(model))
        conversion.mkdir(parents=True)
        state = SimpleNamespace(backend_id="hf", project_root=str(model.parent))
        said: list[str] = []

        class Reached(Exception):
            pass

        with (
            mock.patch.object(
                chat, "_resolve_model_target", return_value=(None, conversion)
            ),
            mock.patch.object(chat, "_unload_model_weights") as unload,
            mock.patch.object(chat, "_emit", said.append),
            mock.patch.object(
                chat, "model_dir_has_complete_weights", side_effect=Reached
            ),
        ):
            chat.switch_session_model(state, "hf:conversion")
            unload.assert_not_called()
            self.assertIn("needs its HF folder next to it", said[-1])
            model.mkdir()
            (model / "config.json").write_text("{}", encoding="utf-8")
            with self.assertRaises(Reached):
                chat.switch_session_model(state, "hf:conversion")
            self.assertEqual(
                chat.model_dir_has_complete_weights.call_args.args, (model,)
            )
            self.assertIn(f"loading {model}", said[-1])


class LoadTests(unittest.TestCase):
    def test_load_takes_the_mlx_weights_and_keeps_the_hf_processor(self) -> None:
        from backend.hf import backend

        loaded = MlxCausalLM(
            object(), model_type="gemma4_unified", generation_config=None
        )
        with (
            mock.patch.object(mlx_engine, "engine_for", return_value="mlx"),
            mock.patch.object(
                backend.AutoProcessor, "from_pretrained", return_value="processor"
            ) as processor,
            mock.patch.object(MlxCausalLM, "load", return_value=loaded) as load,
            mock.patch.object(
                backend, "_read_model_type", return_value="gemma4_unified"
            ),
        ):
            # 4bit would need CUDA on the PyTorch path; the MLX weights are 4-bit already.
            got = backend.load_processor_and_model("/models/g", "4bit")
            self.assertEqual(got, ("processor", loaded))
            processor.assert_called_once_with("/models/g", local_files_only=True)
            load.assert_called_once_with(
                "/models/g", model_type="gemma4_unified", tokenizer="processor"
            )
            with mock.patch.object(mlx_engine, "source_dir", return_value="/models/g"):
                backend.load_processor_and_model("/models/g-mlx-4bit", "none")
            self.assertEqual(load.call_args.args, ("/models/g",))
            with (
                mock.patch.object(
                    backend,
                    "bitsandbytes_config",
                    side_effect=RuntimeError("torch path"),
                ),
                self.assertRaisesRegex(RuntimeError, "torch path"),
            ):  # an adapter needs PyTorch
                backend.load_processor_and_model("/models/g", "none", adapter_path="/a")


class ConvertTests(unittest.TestCase):
    def test_writes_next_to_the_weights_and_only_when_complete(self) -> None:
        model = Path(tempfile.mkdtemp()) / "m"
        model.mkdir()
        (model / "config.json").write_text("{}", encoding="utf-8")
        seen: dict[str, object] = {}

        def fake_convert(**kwargs):
            seen.update(kwargs)
            Path(kwargs["mlx_path"]).mkdir()
            (Path(kwargs["mlx_path"]) / "config.json").write_text(
                "{}", encoding="utf-8"
            )

        with mock.patch.dict(
            sys.modules, {"mlx_lm.convert": SimpleNamespace(convert=fake_convert)}
        ):
            self.assertEqual(mlx_engine.convert(str(model)), mlx_dir(str(model)))
            self.assertTrue(str(seen["mlx_path"]).endswith("m-mlx-4bit.part"))
            self.assertEqual((seen["quantize"], seen["q_bits"]), (True, 4))
            self.assertTrue((mlx_dir(str(model)) / "config.json").is_file())
            with self.assertRaises(FileExistsError):
                mlx_engine.convert(str(model))

    def test_a_failed_conversion_leaves_the_model_on_pytorch(self) -> None:
        model = Path(tempfile.mkdtemp()) / "m"
        model.mkdir()
        (model / "config.json").write_text("{}", encoding="utf-8")

        def broken(**kwargs):
            Path(kwargs["mlx_path"]).mkdir()
            raise MemoryError("out of memory")

        with (
            mock.patch.dict(
                sys.modules, {"mlx_lm.convert": SimpleNamespace(convert=broken)}
            ),
            mock.patch.object(mlx_engine, "mlx_supported", return_value=True),
            self.assertRaises(MemoryError),
        ):
            mlx_engine.convert(str(model))
        with mock.patch.object(mlx_engine, "mlx_supported", return_value=True):
            self.assertEqual(engine_for(str(model)), "torch")
        self.assertFalse(Path(str(mlx_dir(str(model))) + ".part").exists())

    def test_only_local_folders_convert_and_errors_are_one_line(self) -> None:
        # mlx_lm would take a missing folder for a Hub repo id and download it.
        with (
            mock.patch.dict(
                sys.modules, {"mlx_lm.convert": SimpleNamespace(convert=None)}
            ),
            mock.patch.object(mlx_engine, "mlx_supported", return_value=True),
            mock.patch("sys.stderr") as err,
        ):
            self.assertEqual(mlx_engine.main(["fakeorg/not-a-local-dir"]), 1)
        self.assertIn(
            "not a local HF model folder",
            "".join(str(c) for c in err.write.call_args_list),
        )


class SamplingTests(unittest.TestCase):
    def test_caller_values_win_and_generation_config_fills_the_rest(self) -> None:
        gen = SimpleNamespace(do_sample=True, temperature=1.0, top_p=0.95, top_k=64)
        none = {"temperature": None, "top_p": None, "top_k": None, "do_sample": None}
        self.assertEqual(
            sampling(gen, **none), {"temp": 1.0, "top_p": 0.95, "top_k": 64}
        )
        self.assertEqual(sampling(gen, **{**none, "temperature": 0.3})["temp"], 0.3)
        self.assertEqual(
            sampling(gen, **{**none, "do_sample": False}),
            {"temp": 0.0, "top_p": 0.0, "top_k": 0},
        )
        self.assertEqual(
            sampling(None, **none)["temp"], 0.0
        )  # transformers' default is greedy


class GenerateTests(unittest.TestCase):
    """generate() against a fake generate_step: no MLX and no weights needed."""

    def _generate(self, tokens: list[int], **kwargs):
        calls: dict[str, object] = {}

        def generate_step(prompt, model, **kw):
            calls.update(kw, prompt=prompt)
            yield from ((t, None) for t in tokens)

        fake_mx = SimpleNamespace(
            array=list,
            eval=lambda arrays: None,
            random=SimpleNamespace(seed=calls.setdefault("seeds", []).append),
        )
        fake_modules = {
            "mlx": SimpleNamespace(core=fake_mx),
            "mlx.core": fake_mx,
            "mlx_lm": SimpleNamespace(),
            "mlx_lm.generate": SimpleNamespace(generate_step=generate_step),
            "mlx_lm.models": SimpleNamespace(),
            "mlx_lm.models.cache": SimpleNamespace(make_prompt_cache=lambda m: []),
            "mlx_lm.sample_utils": SimpleNamespace(
                make_sampler=lambda **kw: ("sampler", kw),
                make_logits_processors=lambda **kw: calls.update(rep=kw) or ["rep"],
            ),
        }
        model = MlxCausalLM(
            object(),
            model_type="gemma4_unified",
            generation_config=SimpleNamespace(eos_token_id=[1, 106]),
            eos={50},
        )
        with mock.patch.dict(sys.modules, fake_modules):
            out = model.generate(
                torch.tensor([[2, 5, 7]]),
                max_new_tokens=8,
                attention_mask=torch.ones(1, 3),
                **kwargs,
            )
        return out, calls

    def test_returns_prompt_and_new_ids_and_stops_at_eos(self) -> None:
        out, calls = self._generate([11, 12, 106, 13])
        self.assertEqual(out.tolist(), [[2, 5, 7, 11, 12, 106]])
        self.assertEqual(calls["prompt"], [2, 5, 7])
        self.assertEqual(calls["max_tokens"], 8)
        self.assertEqual(
            calls["sampler"], ("sampler", {"temp": 0.0, "top_p": 0.0, "top_k": 0})
        )
        self.assertIsNone(calls["logits_processors"])

    def test_sampling_and_repetition_penalty_reach_mlx(self) -> None:
        _out, calls = self._generate(
            [3],
            do_sample=True,
            temperature=0.7,
            top_p=0.9,
            top_k=40,
            repetition_penalty=1.1,
        )
        self.assertEqual(
            calls["sampler"], ("sampler", {"temp": 0.7, "top_p": 0.9, "top_k": 40})
        )
        self.assertEqual(calls["logits_processors"], ["rep"])
        # transformers penalises the whole sequence, the prompt included.
        self.assertEqual(calls["rep"]["repetition_context_size"], 3 + 8)

    def test_seed_reaches_mlx_and_tokenizer_eos_stops(self) -> None:
        out, calls = self._generate([11, 50, 12], seed=7)
        self.assertEqual(calls["seeds"], [7])
        self.assertEqual(out.tolist(), [[2, 5, 7, 11, 50]])
        _out, calls = self._generate([3], repetition_penalty=1.0)
        self.assertIsNone(calls["logits_processors"])  # 1.0 is no penalty

    def test_images_are_refused_not_dropped(self) -> None:
        with self.assertRaisesRegex(NotImplementedError, "SOPHON_HF_ENGINE=torch"):
            self._generate([3], pixel_values=torch.zeros(1))


class PrefixCacheTests(unittest.TestCase):
    T = 9  # the turn-opening token

    def test_a_prompt_extending_the_last_one_prefills_only_the_new_part(self) -> None:
        prefilled, tails, caches = [], [], []

        class Arr(list):
            def __getitem__(self, i):
                return self if i is None else list.__getitem__(self, i)

        def model(x, cache):
            prefilled.append(list(x))
            cache.append(SimpleNamespace(state=len(x)))

        def generate_step(prompt, _model, **kw):
            tails.append(list(prompt))
            caches.append([c.state for c in kw["prompt_cache"]])
            # Generation must not leak into the saved prefix.
            kw["prompt_cache"].append(SimpleNamespace(state="generated"))
            yield (1, None)

        fake_mx = SimpleNamespace(array=Arr, eval=lambda arrays: None)
        fakes = {
            "mlx": SimpleNamespace(core=fake_mx),
            "mlx.core": fake_mx,
            "mlx_lm": SimpleNamespace(),
            "mlx_lm.generate": SimpleNamespace(generate_step=generate_step),
            "mlx_lm.models": SimpleNamespace(),
            "mlx_lm.models.cache": SimpleNamespace(make_prompt_cache=lambda m: []),
            "mlx_lm.sample_utils": SimpleNamespace(
                make_sampler=lambda **kw: None, make_logits_processors=lambda **kw: None
            ),
        }
        lm = MlxCausalLM(
            model,
            model_type="gemma4",
            generation_config=SimpleNamespace(eos_token_id=1),
            turn_start=self.T,
        )
        T = self.T
        first = [2, 5, T, 6, 7, T, 8]  # system, user turn, generation header
        # The answer re-rendered without its thought channel, a new user turn, the header.
        second = first[:5] + [T, 8, 30, 31, T, 6, 40, T, 8]
        with mock.patch.dict(sys.modules, fakes):
            # A retry sends the same prompt again: it reuses the prefix, prefilling nothing.
            for prompt in (first, second, second, second, [3, T, 8]):
                lm.generate(torch.tensor([prompt]), max_new_tokens=4)
        self.assertEqual(prefilled, [[2, 5, T, 6, 7], [T, 8, 30, 31, T, 6, 40], [3]])
        self.assertEqual(tails, [[T, 8]] * 5)
        self.assertEqual(caches, [[5], [5, 7], [5, 7], [5, 7], [1]])

    def test_turn_token_lookup(self) -> None:
        tok = SimpleNamespace(get_vocab=lambda: {"<|turn>": 105, "<|im_start|>": 3})
        self.assertEqual(mlx_engine.turn_start_id(tok), 105)
        self.assertIsNone(mlx_engine.turn_start_id(None))


class ParityTests(unittest.TestCase):
    def test_suppress_tokens_get_no_probability(self) -> None:
        try:
            import mlx.core as mx
        except ImportError:
            self.skipTest("needs the mlx extra")
        (suppress,) = mlx_engine._suppressor(SimpleNamespace(suppress_tokens=[1, 3]))
        got = suppress(None, mx.zeros((1, 5))).tolist()[0]
        self.assertEqual(got, [0.0, float("-inf"), 0.0, float("-inf"), 0.0])
        self.assertEqual(mlx_engine._suppressor(None), [])

    def test_generate_response_passes_the_seed_to_mlx_only(self) -> None:
        from backend.hf.backend import generate_response

        class Proc:
            def apply_chat_template(self, messages, **kw):
                return "t"

            def __call__(self, text, return_tensors):
                return SimpleNamespace(
                    to=lambda device: {"input_ids": torch.tensor([[1, 2]])}
                )

            def decode(self, ids, skip_special_tokens=False):
                return "x"

        seen: list[dict] = []
        for engine in ("mlx", "torch"):
            model = SimpleNamespace(
                engine=engine, device="cpu", generation_config=None,
                generate=lambda **kw: seen.append(kw) or torch.tensor([[1, 2, 3]]),
            )  # fmt: skip
            msgs = [{"role": "user", "content": [{"type": "text", "text": "hi"}]}]
            generate_response(Proc(), model, msgs, 4, False, seed=7)
        self.assertEqual([kw.get("seed") for kw in seen], [7, None])

    def test_unloading_closes_an_mlx_model(self) -> None:
        from cli import chat

        closed: list[bool] = []
        state = SimpleNamespace(processor=1, tts_engine=None, sst_engine=None)
        state.model = SimpleNamespace(engine="mlx", close=lambda: closed.append(True))
        chat._unload_model_weights(state)
        self.assertEqual((closed, state.model), ([True], None))

    def test_eval_records_the_engine(self) -> None:
        from eval import runner

        out = Path(tempfile.mkdtemp())
        task = SimpleNamespace(id="t", defaults=SimpleNamespace(max_examples=1))
        config = SimpleNamespace(
            backend="hf", limit=0, out_dir=out, run_id="r", split="test"
        )
        model = SimpleNamespace(engine="mlx")
        with (
            mock.patch.object(runner, "_serialize_config", return_value={}),
            mock.patch.object(runner, "_prepare_hf", return_value=(None, model, None)),
            mock.patch.object(runner, "_resolved_generation_params", return_value=dict.fromkeys(
                ("max_new_tokens", "temperature", "top_p", "top_k"))),
            mock.patch.object(runner, "iter_examples", return_value=[]),
            mock.patch.object(runner, "_emit"),
        ):  # fmt: skip
            config.repetition_penalty = config.seed = None
            result = runner.run_task(task, config)
        self.assertEqual(result.config["engine"], "mlx")


class ThreadTests(unittest.TestCase):
    """MLX streams belong to the thread that made them (review of PR #20, blocker 1)."""

    def test_load_and_every_turn_run_on_one_thread(self) -> None:
        import threading

        seen: list[str] = []

        def fake_load(path):
            seen.append(threading.current_thread().name)
            return object(), {}

        def fake_generate(prompt, **kw):
            seen.append(threading.current_thread().name)
            return [1]

        fake_utils = SimpleNamespace(load_model=fake_load)
        with (
            mock.patch.dict(
                sys.modules, {"mlx_lm": SimpleNamespace(), "mlx_lm.utils": fake_utils}
            ),
            mock.patch(
                "transformers.GenerationConfig.from_pretrained", side_effect=OSError
            ),
        ):
            lm = MlxCausalLM.load("/models/g", model_type="gemma4", tokenizer=None)
        lm._generate = fake_generate
        turns = [
            threading.Thread(target=lm.generate, args=(torch.tensor([[2, 3]]),))
            for _ in range(2)
        ]
        for t in turns:
            t.start()
            t.join()
        self.assertEqual(len(seen), 3)
        self.assertEqual(len(set(seen)), 1)
        self.assertTrue(seen[0].startswith("sophon-mlx"))
        fake_mx = SimpleNamespace(clear_cache=lambda: seen.append("cleared"))
        with mock.patch.dict(
            sys.modules, {"mlx": SimpleNamespace(core=fake_mx), "mlx.core": fake_mx}
        ):
            lm.close()
        self.assertEqual((seen[-1], lm.model, lm._worker), ("cleared", None, None))


class InterruptTests(unittest.TestCase):
    """Ctrl+C reaches a turn on the worker thread (review of PR #20, round 2, N1)."""

    def _engine(self):
        from concurrent.futures import ThreadPoolExecutor

        return MlxCausalLM(
            object(),
            model_type="gemma4",
            generation_config=None,
            worker=ThreadPoolExecutor(max_workers=1),
        )

    def test_sigint_stops_a_running_turn_within_a_second(self) -> None:
        import signal
        import threading
        import time

        lm = self._engine()
        tokens: list[int] = []

        stops: list[threading.Event] = []

        def long_turn(prompt, *, stop, **kw):
            stops.append(stop)
            while not stop.is_set() and len(tokens) < 500:  # 5 s without a stop
                tokens.append(1)
                time.sleep(0.01)
            return tokens

        lm._generate = long_turn
        # From another thread, as a terminal's Ctrl+C may land: a plain wait never wakes.
        threading.Timer(0.3, signal.raise_signal, (signal.SIGINT,)).start()
        start = time.monotonic()
        with self.assertRaises(KeyboardInterrupt):
            lm.generate(torch.tensor([[2]]))
        self.assertLess(time.monotonic() - start, 1.5)
        self.assertLess(len(tokens), 150)  # the worker stopped too, not only the wait
        # The next turn gets its own flag, so the interrupt cannot reach it (round 3, 1).
        tokens.clear()
        lm.generate(torch.tensor([[2]]))
        self.assertEqual(len(tokens), 500)
        self.assertIsNot(stops[1], stops[0])
        lm._worker.shutdown(wait=True)

    T = 9  # the turn-opening token

    def _turn(self, lm, prompt, stop, *, penalty=None):
        return lm._generate(
            prompt, max_new_tokens=50, repetition_penalty=penalty, stop=stop,
            temperature=None, top_p=None, top_k=None, do_sample=None, seed=None,
        )  # fmt: skip

    def _fakes(self, generate_step):
        class Arr(list):
            def __getitem__(self, i):
                return self if i is None else list.__getitem__(self, i)

        fake_mx = SimpleNamespace(array=Arr, eval=lambda arrays: None)
        return {
            "mlx": SimpleNamespace(core=fake_mx),
            "mlx.core": fake_mx,
            "mlx_lm": SimpleNamespace(),
            "mlx_lm.generate": SimpleNamespace(generate_step=generate_step),
            "mlx_lm.models": SimpleNamespace(),
            "mlx_lm.models.cache": SimpleNamespace(make_prompt_cache=lambda m: []),
            "mlx_lm.sample_utils": SimpleNamespace(
                make_sampler=lambda **kw: None, make_logits_processors=lambda **kw: []
            ),
        }

    def test_the_token_loop_stops_on_the_turn_flag(self) -> None:
        import threading

        lm = MlxCausalLM(object(), model_type="gemma4", generation_config=None)
        stop = threading.Event()

        def generate_step(prompt, model, **kw):
            for i in range(100):
                if i == 2:
                    stop.set()
                yield (10 + i, None)

        with mock.patch.dict(sys.modules, self._fakes(generate_step)):
            self.assertEqual(self._turn(lm, [2], stop), [10, 11])

    def test_ctrl_c_stops_the_prefill_and_keeps_the_last_prefix(self) -> None:
        """Round 3, 1 to 3: both prefills stop, and the cancelled prompt saves nothing."""
        import threading

        T, stop = self.T, threading.Event()
        chunks: list[list[int]] = []

        def model(x, cache):
            chunks.append(list(x))
            cache.append(SimpleNamespace(state=len(x)))
            if armed:
                stop.set()

        def generate_step(prompt, _model, **kw):
            kw["prompt_progress_callback"](0, len(prompt))  # mlx_lm's prefill loop
            yield from ((t, None) for t in decode)

        lm = MlxCausalLM(
            model, model_type="gemma4", generation_config=None, turn_start=T
        )
        first = [2, 5, T, 6, T, 8]
        second = first + [30, T, 7, T, 8]
        with (
            mock.patch.dict(sys.modules, self._fakes(generate_step)),
            mock.patch.object(mlx_engine, "PREFILL_STEP", 2),
        ):
            armed, decode = False, [1]
            self._turn(lm, first, stop)
            kept = lm._prefix
            self.assertEqual(kept[0], [2, 5, T, 6])
            armed = True  # Ctrl+C during the first chunk of the new part
            with self.assertRaises(KeyboardInterrupt):
                self._turn(lm, second, stop)
            self.assertEqual(len(chunks), 3)  # stopped before the second chunk
            self.assertIs(lm._prefix, kept)
            # The penalty path prefills inside generate_step: its callback stops it.
            with self.assertRaises(KeyboardInterrupt):
                self._turn(lm, second, stop, penalty=1.1)
            # Cancelled while decoding: the prefix the cancelled prompt saved is dropped.
            armed, stop = False, threading.Event()
            decode = iter(lambda: stop.set() or 1, None)
            self._turn(lm, second, stop)
            self.assertIs(lm._prefix, kept)
            # A turn that fails, or is interrupted with no worker to set its flag, too.
            for error in (RuntimeError("Metal"), KeyboardInterrupt()):
                decode = iter(lambda e=error: (_ for _ in ()).throw(e), None)
                with self.assertRaises(type(error)):
                    self._turn(lm, second, threading.Event())
                self.assertIs(lm._prefix, kept)
            # A turn that finishes keeps its own prefix.
            decode = [1]
            self._turn(lm, second, threading.Event())
            self.assertEqual(lm._prefix[0], second[:-2])

    def test_a_closed_engine_refuses_turns_clearly(self) -> None:
        lm = self._engine()
        fake_mx = SimpleNamespace(clear_cache=lambda: None)
        with mock.patch.dict(
            sys.modules, {"mlx": SimpleNamespace(core=fake_mx), "mlx.core": fake_mx}
        ):
            lm.close()
        with self.assertRaisesRegex(RuntimeError, "unloaded"):
            lm.generate(torch.tensor([[2]]))
        lm.closed = False  # a turn that got past the check before close()
        with self.assertRaisesRegex(RuntimeError, "unloaded"):
            lm.generate(torch.tensor([[2]]))

    def test_the_stop_reason_knows_the_tokenizer_eos(self) -> None:
        from backend.hf.backend import _resolve_eos_ids

        lm = MlxCausalLM(
            object(), model_type="gemma4", generation_config=None, eos={50}
        )
        self.assertEqual(_resolve_eos_ids(lm, None), [50])
        self.assertEqual(_resolve_eos_ids(lm, [7]), [7])


if __name__ == "__main__":
    unittest.main()
