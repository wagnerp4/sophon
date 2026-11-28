# Engine: local inference on Hugging Face weights (`sophon-engine`)

Umbrella: [next-sandbox-engine.md](next-sandbox-engine.md). Sandbox for the runtime: [sandbox.md](sandbox.md). Placement: [subagents.md](subagents.md).

The question was whether sophon can drop Ollama and LM Studio and run its own local model on Hugging Face weights. Yes. For full-precision weights the plain HF path is already near what the card does. The open problem is 4-bit, which every 12B to 27B model needs on 24 GB and where today's path is slow. This plan builds the engine around that and gates the switch on a measurement.

## Current behavior

- Three local paths. `auto` picks Ollama, then LM Studio, then HF. Here Ollama is installed with no models. LM Studio holds three GGUF files (gemma-4-12B QAT Q4_0, Qwen3.8-27B Q4_K_M, Nemotron-3-Nano-4B) and is the working path. The only Hugging Face LLM weights on disk are Llama-2 7B in WSL. The `gemma-4-12B-it` Hub cache entry is an empty ref.
- The HF path loads into the TUI process and calls `model.generate` once per completion. No streaming, no stop hook, no cache kept between calls. bitsandbytes quantizes at every load.
- Tool calls are parsed from text in `tool_parse.py` (processor schema when present, regex otherwise). Nothing constrains the decode.
- The context builder emits several system messages (memory, skills, retrieval) ahead of the conversation and appends the reply budget, tool hints and the open editor buffer to the first one. Strict templates reject that: Llama-2's raises `Conversation roles must alternate` on two system messages and drops `tools=` silently. Volatile text that early also defeats any prefix cache, LM Studio's included.
- Tool schemas plus tool hints are a static prefix of 2,963 tokens for the default 20 tools and 6,023 for all 36 (Llama-2 tokenizer).
- tok/s in `/setup` and [subagents.md](subagents.md) comes from a formula.

## Measured baseline

2026-11-28. Llama-2 7B chat, RTX 3090 Ti through WSL2, torch 2.11 cu126, transformers 5.10.2. Prompt 2,441 tokens built from the real default tool prefix, greedy, 128 new tokens. Turn 2 appends the reply and a tool result: 2,600 tokens, 2,441 shared with turn 1.

| Path | Load | VRAM peak | Prefill, 2,600 tok | Decode | Turn-2 first token, cold to reused |
| --- | --- | --- | --- | --- | --- |
| 4-bit NF4 (today's `4bit`) | 275 s | 5.2 GiB | 0.64 s | 16.5 tok/s | 0.645 s to 0.134 s |
| fp16 (today's `none`) | 257 s | 14.0 GiB | 0.91 s | 43.0 tok/s | 0.908 s to 0.066 s |
| fp16, static cache with compile | 60 s more, once | | | whole request 4.08 s to 3.7-3.9 s | |

Single runs, except the NF4 reuse cell, which comes from a second run with a filler prefix of the same length and three repeats: the first reused call took 0.39 s, the next two 0.13 s. One-off probes, not committed. Step 1 makes them repeatable.

What the numbers say:

1. Decode dominates. A tool round here is about 0.65 s of prefill and 7.8 s of decode on 4-bit. Speed work goes to decode first.
2. 4-bit is 2.6 times slower than fp16 on the same weights. A single-token forward costs 50 to 62 ms on NF4 against 23 ms on fp16, while a 2,600-token prefill is no slower, which points at a per-call cost. This is the gap to close. LM Studio on the same model is the number to beat and is not measured yet.
3. Prefix reuse works through `generate()`'s public arguments. Pass the kept `past_key_values` with the full ids and it evaluates only the new suffix. Output matched the cold run. At 2.6k tokens that saves about half a second per round. The saving grows with context, which a 4k-window model cannot show.
4. Static cache with compile moved one request by under 10 percent after a 60 s compile. Low priority.
5. Load is disk-bound. The WSL image on `D:` read 51 MB/s, `/mnt/c` read 195 MB/s. A quantized copy would also be about 3.5 times smaller.
6. One sample each: removing accelerate's dispatch hooks took a single-token NF4 forward from 62 ms to 50 ms. Check in step 1.

## Locks

1. Dependencies stay `torch`, `transformers`, `safetensors`, `tokenizers`, `huggingface_hub`. No llama.cpp, no daemon. Extra quantization libraries only behind an optional extra.
2. The engine is its own process with an OpenAI-compatible HTTP API. The TUI is a client. A model crash does not take the TUI down, one resident model serves TUI, REPL, eval and children, and a process is the unit a sandbox can hold.
3. Linux first. On this machine the engine runs in WSL, where CUDA, triton and Landlock were verified. The Windows TUI reaches it through WSL's localhost forwarding (confirm in step 5). Native Windows runs the same code without compile and without the engine sandbox.
4. Measure before and after. Every step lands with a bench row. A step that does not move its metric does not merge.
5. Ollama and LM Studio stay as backends and as the reference. Independent means not required.
6. One compute stream. Forwards are serialized. Slots share weights. No second resident model without the placement solver in [subagents.md](subagents.md).
7. Safetensors only (`use_safetensors=True`). `trust_remote_code` stays off unless the engine profile allows it.
8. The in-process `hf` backend stays as it is until the gate in step 12.
9. Each substep is one commit of about 150 changed lines, test included.

## Shape

```text
sophon-engine serve --preset NAME --port 8765        WSL / Linux
  weights   Hub safetensors, optional quantized copy on disk
  runtime   transformers model classes, generate() through its hooks.
            An own decode loop only if the bench asks for one
  slots     (token ids, KV cache) per client, longest-common-prefix reuse
  api       /v1/models, /v1/chat/completions with SSE, /health, /slots
clients     TUI, REPL, eval, subagents  ->  backend id `engine` (openai_compat, local)
```

## Substeps

1. Bench. `sophon-benchmark perf` with three fixed prompts: short chat, the 3k tool prefix, a replayed 6-round tool loop. Metrics: load, first token cold and reused, prefill, decode, VRAM peak, tool-call validity. JSONL under `data/bench/`. Runs against `hf`, `lmstudio`, `ollama`, `engine`. `/setup` shows measured rows. First output: LM Studio against HF on the reference model.
2. Prompt layout, behind `SOPHON_STABLE_PREFIX`. One system message with static text. Deterministic tool order. Reply budget, editor buffer, retrieval and memory turns move into the last user turn. Test: two consecutive turns share a byte-identical prefix, and Llama-2's template renders the result. Helps LM Studio today.
3. 4-bit decode track. This is the risk, and it starts as soon as step 1 has numbers. Measure NF4 with and without dispatch hooks, 8-bit, and the schemes transformers already wraps (torchao, quanto, HQQ, GPTQ and AWQ checkpoints) on decode tok/s, VRAM and `/eval model` accuracy. Read each library's current docs before trusting a prior. Own kernels only if that table leaves a gap and a profile names where the time goes.
4. Engine core in `src/backend/engine/`. A session with a slot cache: longest common prefix, `crop`, `generate` with the kept cache, streamer, stop criteria for cancel. Tests on a tiny random Llama built in-process on CPU, no download: reused output equals cold output and the cache length is exact.
5. Server. stdlib `ThreadingHTTPServer`, one GPU worker with a queue, SSE, cancel on disconnect, `/health`, `/slots`. Entry point `sophon-engine`.
6. Client. `engine` in `ProviderSpec`. An SSE reader in `openai_compat` feeds the TUI heartbeat and Esc closes the stream. The same reader serves LM Studio and the API backends. `auto` order stays unchanged.
7. Tool calls. Template-native `tools=`, a parser per template family, schema-constrained decoding once a call opens. Metric: validity on the bench loop.
8. Fast load. Quantize once, store the result as safetensors under `data/engine/cache/<repo>@<rev>/<scheme>/`, load from there. Metric: load seconds.
9. Engine sandbox. The server starts inside a profile: weights read-only, cache writable, bind its own port, no outbound connect, `HF_HUB_OFFLINE=1`. Needs [sandbox.md](sandbox.md) steps 1, 2 and 4. This is "assign the runtime".
10. Shared slots for children. N harness clones on one model, a cache per slot, queued turns. Replaces in-process inherit.
11. Draft decoding. `assistant_model` with a 2B in leftover VRAM, prompt-lookup for edit-heavy output. Only if the bench shows a gain on 4-bit.
12. Gate. On the reference model the engine must reach LM Studio's decode within 15 percent, beat it on reused first token and match it on tool validity. Then `auto` prefers `engine`. If it fails, the result is recorded and LM Studio stays the default for that model.

Steps 4 to 6 are plumbing with known outcomes. Step 3 decides whether the engine replaces LM Studio or sits beside it.

## Done when

- Step 1's table exists for LM Studio and for the engine on the reference model.
- TUI chat and a tool loop run against `sophon-engine` with streaming and Esc.
- A second turn reuses the first turn's cache, visible in `/slots`.
- The gate has a recorded result, pass or fail.

## Out

- GGUF import and llama.cpp bindings.
- Multi-GPU, batched decode across slots, training.
- Removing `ollama` or `lmstudio`.
- Own CUDA kernels before step 3 says where the time goes.

## Host setup (human, once)

```bash
rm -rf .venv && uv sync --extra tui --extra finetune   # WSL checkout only
```

The current WSL `.venv` holds Python 3.10 packages under a 3.11 interpreter and imports nothing. The Windows tree has its own venv and is not affected.

Keep engine weights on `C:` and read them through `/mnt/c`, or move the WSL image off `D:`. The reference model needs a download first: `gemma-4-12B-it` is gated and about 24 GB at bf16 by parameter count.

## Relation to vault notes

- `Sophon/Harness/Efficiency`: "measure first" is step 1, its cache layout is step 2, and "change what the harness sends" is the rule behind both.
- `Engineering/Self-Hosting` and `Systems Engineering/Sandboxing` describe the Ollama and llama.cpp setup this replaces. They stay valid as the fallback.
