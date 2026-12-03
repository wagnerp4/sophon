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


from backend.hf import mlx_engine
from backend.hf.mlx_engine import engine_for, mlx_dir, sampling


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
