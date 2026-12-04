from __future__ import annotations

# Modules bitsandbytes must not quantize, per model type. Gemma 4 unified casts pixels to the dtype
# of its patch layer's weight, which is uint8 once quantized, and then fails on the first image.
# Names match from the start of the module path, hence the "model." prefix. Naming any module
# replaces the quantizer's own default, the output head, so that is listed too.
QUANTIZATION_SKIPS: dict[str, tuple[str, ...]] = {
    "gemma4_unified": ("model.embed_vision", "model.embed_audio", "lm_head"),
}

BUILTIN_SPECIAL_TOKEN_PATTERNS: tuple[str, ...] = (
    r"</s>",
    r"<s>",
    r"<\|endoftext\|>",
    r"<\|end_of_text\|>",
    r"<\|begin_of_text\|>",
    r"<\|eot_id\|>",
    r"<\|start_header_id\|>",
    r"<\|end_header_id\|>",
    r"<\|im_start\|>",
    r"<\|im_end\|>",
    r"<\|user\|>",
    r"<\|assistant\|>",
    r"<\|system\|>",
    r"<\|turn>[a-zA-Z_]+\n",
    r"<\|channel>[a-zA-Z_]+\n",
    r"<\|think\|>",
    r"<\|tool>",
    r"<\|tool_call>[^\s]*",
    r"<\|tool_response>",
    r"<\|image\|>",
    r"<\|audio\|>",
    r"<\|video\|>",
    r"<bos>",
    r"<eos>",
    r"<pad>",
)

DEFAULT_LOCAL_DIR = "models/meta-llama-Llama-2-7b-chat-hf"
