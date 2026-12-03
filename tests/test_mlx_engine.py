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

import torch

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
            load.assert_called_once_with("/models/g", model_type="gemma4_unified")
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

        fake_mx = SimpleNamespace(array=list)
        fake_modules = {
            "mlx": SimpleNamespace(core=fake_mx),
            "mlx.core": fake_mx,
            "mlx_lm": SimpleNamespace(),
            "mlx_lm.generate": SimpleNamespace(generate_step=generate_step),
            "mlx_lm.sample_utils": SimpleNamespace(
                make_sampler=lambda **kw: ("sampler", kw),
                make_logits_processors=lambda **kw: ["rep"],
            ),
        }
        model = MlxCausalLM(
            object(),
            model_type="gemma4_unified",
            generation_config=SimpleNamespace(eos_token_id=[1, 106]),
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

    def test_images_are_refused_not_dropped(self) -> None:
        with self.assertRaisesRegex(NotImplementedError, "SOPHON_HF_ENGINE=torch"):
            self._generate([3], pixel_values=torch.zeros(1))


if __name__ == "__main__":
    unittest.main()
