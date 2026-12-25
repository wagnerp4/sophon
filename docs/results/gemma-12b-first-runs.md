# Gemma 12B runs: eval smoke and a 5-task Terminal-Bench, local, no spend

Repeat of the [Nemotron 4B runs](nemotron-4b-rerun-and-terminus.md) with a larger local model:
Gemma 4 12B instruction-tuned, QAT Q4_0 GGUF (6,975,878,560 bytes), llama.cpp CUDA server. Sophon
on `origin/main` at `1989140`, which includes #87, #88, #90 and #91. Temperature 0, max output 2048.

**The budgets differ from the Nemotron runs.** At this model's speed the Nemotron budgets (300 s per
eval attempt, 1500 s per Sophon trial) end almost every attempt before the first tool call. Both
harnesses were given 3600 s per task, and the eval attempts 1800 s. Timeouts are counted as results
below. The sample is 5 tasks, not 10, because a full 10-task run for both harnesses would not fit
the time limit.

## Setup

| Item | Value |
| --- | --- |
| Machine | WSL2, 31 GB RAM, GTX 1060 6 GB |
| Model | Gemma 4 12B IT, QAT Q4_0 GGUF, read-only from the Windows model folder |
| Server | `ghcr.io/ggml-org/llama.cpp:server-cuda`, digest `sha256:c6ad467a2ce5…` (the local image; Gemma loaded with it) |
| Server flags | `-c 16384 --parallel 1 --jinja --alias gemma-12b`, no `-ngl` (auto-fit) |
| Context | 16,384 tokens. 32,768 was tried first: 3.7 tok/s generation. 16,384 gave 4.8 tok/s on a 200-token probe, so 16k was kept |
| Offload | Auto-fit put 24 of 48 layers on the GPU (about 4.1 GB), flash attention on, 1 GB headroom |
| Speed | Generation about 3 to 5 tok/s. Prefill about 140 tok/s on a 7k-token prompt |
| Tool calls | Structured `tool_calls` came back from the server's chat template on a first probe, so the text parser was not needed for that probe. Not checked across the runs |
| Sophon | `lmstudio` backend, `SOPHON_LM_STUDIO_HOST` to the server. Eval `--temperature 0 --top-p 1.0 --max-new-tokens 2048`. Terminal-Bench: `max_rounds 30`, `timeout_s 3600`, `max_new_tokens 2048`, `sandbox_profile full`, same five allowed shell rules |
| Terminus 2 | Harbor's `terminus-2`, LiteLLM against the host server, `temperature 0`, `max_turns 30`, `max_tokens 2048` |
| Harbor | 0.31.0, `terminal-bench@2.0`, 2 CPUs and 4096 MB per task container, one trial at a time, agent timeout 3600 s for both harnesses |
| Tasks | First five of the Nemotron list: `cobol-modernization`, `largest-eigenval`, `tune-mjcf`, `mteb-retrieve`, `pytorch-model-cli` |

## Agent eval smoke: `eval-agent --tasks smoke --attempts 1`

One attempt per task, not three. Per-attempt budget 1800 s, 12 rounds. The task files were copied
to a scratch folder with that budget; the repo's task files are unchanged.

| Task | Result | Rounds | Tokens | Seconds |
| --- | --- | --- | --- | --- |
| bugfix-pagination | pass | 11 | 20,111 | 518 |
| data-count-errors | fail, max rounds | 12 | 10,125 | 145 |
| edit-add-changelog-entry | fail, max rounds | 12 (8 calls) | 9,887 | 131 |
| read-package-version | fail, max rounds | 12 | 11,312 | 255 |
| refactor-vat-constant | pass | 6 | 7,522 | 257 |
| **Suite** | **2/5 (40.0%)**, 95% interval 11.8% to 76.9% | | | |

Infra errors 0. No attempt hit the time budget.

## Terminal-Bench 2.0: 5 tasks, 1 attempt each

Reward is binary, so every trial is 0 here. The columns that differ are the status and the cause.

### Sophon

| Task | Reward | Sophon status | Rounds (tool calls) | Input / output tokens | Trial wall (s) |
| --- | --- | --- | --- | --- | --- |
| cobol-modernization | 0 | error: timeout at 3600 s | 0 reported (11 ran) | 56,515 / 11,342 | 3,576 |
| largest-eigenval | 0 | error: timeout | 0 reported (6 ran) | 8,438 / 1,769 | 1,401 |
| mteb-retrieve | 0 | completed | 7 (7) | 18,490 / 3,408 | 1,556 |
| pytorch-model-cli | 0 | truncated | 12 (12) | 62,893 / 10,953 | 2,254 |
| tune-mjcf | 0 | max rounds (30) | 30 (14) | 187,979 / 10,882 | 2,323 |

Verifier tests passed and failed per trial are in the job folders, which stay on the machine that
ran them (see the reproduce section). The two timeouts ran tool calls before the timeout: 11 and 6. The result files report 0 for both, because of a counting bug that is fixed in [#93](https://github.com/wagnerp4/sophon/pull/93). The counts above are from the event logs. Their tests were not reached.

### Terminus 2

| Task | Reward | Harbor exception | Input / output tokens |
| --- | --- | --- | --- |
| cobol-modernization | 0 | AgentTimeoutError (3600 s) | 5,429 / 1,458 |
| largest-eigenval | 0 | AgentTimeoutError (3600 s) | 48,732 / 12,059 |
| mteb-retrieve | 0 | none; completed | 40,089 / 7,576 |
| pytorch-model-cli | 0 | AgentTimeoutError (3600 s) | 6,271 / 5,016 |
| tune-mjcf | not graded | cancelled by hand at the time limit | 11,380 / 4,657 |

Terminus 2 does not write a turn count to `result.json`, so its turns are not in this table.
`tune-mjcf` was cancelled when the time limit was reached. It has no verifier result.

## Results side by side with Nemotron

| Run | Model | Tasks | Pass | Main outcome |
| --- | --- | --- | --- | --- |
| [Sophon, 2048](terminal-bench-2/nemotron-4b-after-2048-10tasks/) | Nemotron 4B | 10 | 0/10 | 5 truncated, budget not hit |
| [Terminus 2, 2048](terminal-bench-2/terminus2-nemotron-4b-2048-10tasks/) | Nemotron 4B | 10 | 0/10 | 8 hit the 30-turn cap |
| Sophon, 3600 s | Gemma 12B | 5 | 0/5 | 2 timeouts (11 and 6 tool calls ran), 1 completed, 2 ended by truncation or max rounds |
| Terminus 2, 3600 s | Gemma 12B | 4 graded + 1 cancelled | 0/4 | 3 timeouts, 1 completed |
| Agent eval smoke | Nemotron 4B (3 attempts, 2048) | 15 attempts | 8/15 (53.3%) | |
| Agent eval smoke | Gemma 12B (1 attempt, 1800 s) | 5 attempts | 2/5 (40.0%) | |

The Gemma eval pass rate is over 5 attempts and cannot be compared with the 15-attempt Nemotron rate
with any confidence. The Terminal-Bench samples are too small for any pass rate to mean much.

## Top failure modes

1. **Time, not reasoning length.** Gemma spends most of the wall clock in long model calls. The
   timeouts ended the run during a call: `cobol-modernization` made 14 model calls, ran 11 tool
   calls, and its last call hit the client's 600 s request timeout. The model was still generating
   at about 5 tok/s. The last call began with 624 s of budget left, and the 600 s limit ended it
   first. See the investigation note below.
2. **Max rounds in the eval.** Three of five eval attempts used all 12 rounds without a pass.
3. **Sophon truncation.** `pytorch-model-cli` ended `truncated` after 12 tool calls.

## Timeout investigation

The two timeouts were checked against their event logs. Each model call is one request. The
per-call limit in the LM Studio backend is 600 s, unless the caller passes a timeout. The headless
run does not pass one, so a call that runs past 600 s is cut off even when the run's budget is
larger. The trial's last call was cut at 600 s and the server cancelled its generation (1,632
tokens generated). `largest-eigenval` ended the same way on its seventh call.

Setting `SOPHON_LM_STUDIO_TIMEOUT_S` raises that limit without a code change. It was not set for
these runs, so these results used the 600 s limit.

## Open items

- A fair Gemma comparison needs a faster server (a full offload on a larger GPU, or a smaller
  quantization), or budgets that cover the whole run.
- The 5-task sample and single attempts make any pass rate a placeholder.
- The eval per-task budget is set in each task file. Adding a CLI flag for it would make the change
  visible in the command.

## Reproduce

```bash
docker run -d --name sophon-llama --gpus all -p 127.0.0.1:18434:8080 \
  -v "<models-dir>:/models:ro" ghcr.io/ggml-org/llama.cpp:server-cuda \
  -m /models/gemma-4-12B-it-QAT-Q4_0.gguf --host 0.0.0.0 --port 8080 \
  -c 16384 --parallel 1 --jinja --alias gemma-12b
SOPHON_LM_STUDIO_HOST=http://127.0.0.1:18434/v1 uv run sophon-cli eval-agent \
  --tasks smoke --attempts 1 --backend lmstudio --model gemma-12b \
  --temperature 0 --top-p 1.0 --max-new-tokens 2048 --tasks-dir <task-folder-with-1800s-budget>
```

The Terminal-Bench runs used Harbor job configs with `override_timeout_sec: 3600` on each agent. They
are not copied here. The trial result folders stay on the machine that ran them.
