# First real-model runs: Nemotron 4B, local, no spend

First runs of Sophon's agent harness with a real local model: the `/eval agent` smoke set
(`sophon-cli eval-agent`) and a 10-task Terminal-Bench 2.0 smoke through the Harbor adapter. Both
used one model, no API spend. The raw files are beside this page: [agent eval](agent-eval/smoke-nemotron-4b-t0/)
and [Terminal-Bench](terminal-bench-2/nemotron-4b-t0-10tasks/).

The numbers are small samples. The agent smoke has 15 attempts, and Terminal-Bench has one attempt
per task. Use them to find failures, not to compare harness changes.

## Setup

| Item | Value |
| --- | --- |
| Machine | WSL2 on Windows, 31 GB RAM, GTX 1060 6 GB (Pascal), Docker Desktop |
| Model | NVIDIA-Nemotron-3-Nano-4B, Q4_K_M GGUF (2,837,072,896 bytes), read-only from the Windows model folder |
| Server | `ghcr.io/ggml-org/llama.cpp:server-cuda`, digest `sha256:c6ad467a2ce5…`, OpenAI-compatible |
| Server flags | `-c 32768 --parallel 1 -ngl 99 --jinja --alias nemotron-4b` |
| Context | 32,768 tokens (one slot) |
| Offload | All layers on the GPU. Flash attention was disabled by llama.cpp on this GPU. About 4.3 GB of 6.1 GB VRAM in use |
| Speed | Generation 37.8 tok/s, token-weighted over 253 completions in the server log. Prompt processing 464 tok/s over 61,845 uncached tokens |
| Quantization | Q4_K_M. Gemma 12B and Qwen 27B were not run, because Nemotron's tool calls worked |
| Sophon backend | `lmstudio` backend, `SOPHON_LM_STUDIO_HOST` pointing at the server. No code change for the backend |
| Sampling | temperature 0.0, top-p 1.0, max new tokens 1024 |
| Sophon commit (agent eval) | `2177244` (temperature fix, [#79](https://github.com/wagnerp4/sophon/pull/79)) |
| Sophon commit (Terminal-Bench) | `ed729b4` (adapter fix, [#80](https://github.com/wagnerp4/sophon/pull/80), on top of #79). Clean checkout |

Found while running, and fixed on the stacked branches:

- **Temperature 0 was sampled at 0.7.** `complete_chat_turn` used `or 0.7`, so a requested 0.0
  became 0.7. The first agent-eval run (40%) was made with this bug and is superseded. The
  numbers below are from the fixed code. [#79](https://github.com/wagnerp4/sophon/pull/79).
- **Silent Terminal-Bench trials.** A crash in the task image exited 1 with no output, and the
  adapter recorded it as a clean run. The task's own `eval.py` also shadowed Sophon's `eval` package.
  [#80](https://github.com/wagnerp4/sophon/pull/80).

## Agent eval: `sophon-cli eval-agent --tasks smoke --attempts 3`

Command: `sophon-cli eval-agent --tasks smoke --attempts 3 --backend lmstudio --model nemotron-4b`.
Sandbox `workspace-write` (the eval default), 12 rounds and 300 s per task, command timeout 120 s.

| Task | Kind | Pass | Rate | Mean rounds | Tokens per solved | Seconds per solved |
| --- | --- | --- | --- | --- | --- | --- |
| bugfix-pagination | bug-fix | 3/3 | 100% | 8.0 | 13,664 | 46.0 |
| data-count-errors | shell-data | 0/3 | 0% | 11.3 | - | - |
| edit-add-changelog-entry | file-edit | 1/3 | 33% | 9.0 | 36,690 | 138.1 |
| read-package-version | read-only | 0/3 | 0% | 6.7 | - | - |
| refactor-vat-constant | refactor | 3/3 | 100% | 3.0 | 4,676 | 22.2 |
| **Suite** | | **7/15** | **46.7%** (95% interval 24.8% to 69.9%) | 7.6 | 24,972 | 105.6 |

Infra errors 0%. Invalid tool calls 0%. Tokens 174,806 (reported by the server, not estimated).
`refactor-vat-constant` gave identical token counts on all three attempts (4,676), as greedy
decoding should. Its output is in `results.json`.

## Terminal-Bench 2.0: 10 tasks, 1 attempt

**Sample.** Stratified by difficulty with a fixed seed (20261224): 1 easy, 6 medium, 3 hard.
Excluded before sampling: `build-pov-ray` (agent timeout over 1 h), `sam-cell-seg` (over 1 h),
`mcmc-sampling-stan` and `rstan-to-pystan` (4 CPUs), `install-windows-3.11`, `qemu-alpine-ssh`,
`qemu-startup` (need a VM). The 10 tasks are `cobol-modernization`, `largest-eigenval`,
`tune-mjcf`, `mteb-retrieve`, `pytorch-model-cli`, `nginx-request-logging`,
`financial-document-processor`, `bn-fit-modify`, `gpt2-codegolf`, `sparql-university`.

**Harness.** Harbor 0.31.0, `terminal-bench@2.0` (89 tasks), agent `sophon_tb.agent:SophonAgent`,
`-m lmstudio/nemotron-4b`. Sophon: `--max-rounds 30 --timeout-s 1500`, command timeout 120 s, the
default permission set (five shell rules), sandbox `full` (the container is the boundary).

**Resources.** One trial at a time (`-n 1`). Each task container had 2 CPUs and 4096 MB, set with
`--override-cpus 2 --override-memory-mb 4096`. The task files asked for 1 CPU and 2 GB. Harbor's
agent timeout was 2 times the task's own limit (`--agent-timeout-multiplier 2.0`). Task containers
joined a dedicated Docker network to reach the model (see the
[integration doc](../integrations/terminal-bench/README.md#serve-the-model-where-the-task-containers-can-reach-it)).

### Results

| Task | Reward | Verifier tests | Sophon status | Rounds | Tool calls | Input tokens | Output tokens | Trial wall (s) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| bn-fit-modify | 0 | 9 failed | completed | 1 | 1 | 13,842 | 1,072 | 109 |
| cobol-modernization | 0 | 1 passed, 2 failed | completed | 4 | 4 | 9,048 | 1,590 | 65 |
| financial-document-processor | 0 | 1 passed, 6 failed | completed | 8 | 8 | 114,132 | 1,860 | 136 |
| gpt2-codegolf | 0 | 1 failed | completed | 0 | 0 | 842 | 1,024 | 64 |
| largest-eigenval | 0 | 26 passed, 1 failed | completed | 2 | 2 | 3,065 | 1,505 | 53 |
| mteb-retrieve | not graded | - | not started | - | - | - | - | 6 |
| nginx-request-logging | 0 | 1 passed, 7 failed | completed | 7 | 7 | 45,983 | 2,224 | 102 |
| pytorch-model-cli | 0 | 6 failed | completed | 1 | 1 | 1,701 | 1,722 | 199 |
| sparql-university | 0 | 3 failed | completed | 1 | 1 | 2,050 | 1,593 | 83 |
| tune-mjcf | 0 | 1 passed, 3 failed | completed | 2 | 2 | 4,444 | 1,662 | 76 |

- **Pass rate: 0 of 9 graded trials (0%).** The 95% Wilson interval is 0% to about 30%.
  Reward is binary per task. Five trials passed some tests, and `largest-eigenval` passed 26 of
  27 but still scored 0.
- **Not graded: `mteb-retrieve`.** Harbor's install step refused to run because the image's default
  `python3` is 3.10 and the adapter needs 3.11. The image does have `/usr/bin/python3.11`. This is an
  adapter limit, not a model result (see open items).
- **Tokens.** 195,107 input and 14,252 output tokens in total. Per graded trial: 21,679 input and
  1,584 output. Local backends report no cost (`cost_usd` is null).
- **Wall time.** Trials took a median of 80 s and a maximum of 199 s (`pytorch-model-cli`). No
  trial reached the Sophon time budget (1500 s) or the round budget (30).
- **Oracle check.** The reference solutions score 1.0 on all 10 tasks
  ([oracle results](terminal-bench-2/oracle-10tasks/)). The environment and verifier work, so the
  zeros above are agent results. mteb-retrieve also passes under the oracle.

## Failure modes (event logs, 9 graded trials, 35 model calls)

Counted from `sophon-events.jsonl`: 26 model calls ended in a tool call, 8 ended with
`finish_reason: length` (the 1024-token cap), and 1 ended with `stop` and no content.

1. **Truncated reasoning, no tool call (8 of 9 trials end this way).** Nemotron wrote plain-text
   reasoning until the 1024-token cap, for example "We need to create a binary executable ... Not
   possible." Sophon takes a reply with no tool call as the final answer and ends the run as
   `completed`. `gpt2-codegolf` ended with 0 rounds this way. The round budget is never reached.
2. **Tool call written as text, not parsed (`financial-document-processor`).** The last turn ended with
   `finish_reason: stop`, and its content held a `<tool_call>` block with malformed tags (a `</parameter>`
   with no opening tag). llama.cpp did not parse it, so Sophon ended the run on that text after 8
   rounds.
3. **Degenerate repetition (`sparql-university`).** The reply repeated `"NO", "NO", ...` until the cap.

Infra failures in the final run: one (`mteb-retrieve`, the Python check above). The earlier aborted run
also had one `EnvironmentStartTimeoutError` on `mteb-retrieve`, when `docker compose up` ran past 600 s.

## Not counted, and why

- **Terminal-Bench run on #79 but before #80.** All 10 tasks ran with the temperature fix only.
  Seven trials completed with reward 0. `largest-eigenval` and `tune-mjcf` gave no result, which is
  the shadowing bug. `mteb-retrieve` hit the Python 3.10 check. Its completed trials match the final
  run in rounds and token counts, except `nginx-request-logging` (45,910 input tokens, not 45,983).
  Greedy decoding was not fully repeatable on this server. This run is superseded by the final one
  above, and its files are not in the repo.
- **An earlier Terminal-Bench attempt** (about 8 trials, stopped by hand, before #79 and #80).
  Temperature was 0.7, and it hit the silent-failure bug. Its files are not in the repo.
- **First agent eval** (40%, 6 of 15) ran at temperature 0.7 because of the bug.

## Open items

- **End-of-turn on truncation.** A `length` finish with no tool call should not end the run as
  `completed`. It should continue, or count as truncated. This is the largest single cause of the
  zeros above. Not fixed here: it changes the harness loop, and it needs its own item and eval.
- **Text tool calls.** When a reply has `<tool_call>` text and no parsed call, fail loudly or parse
  it. Not fixed here.
- **Adapter Python check.** The adapter's install step should use `python3.11` when `python3` is
  older. `mteb-retrieve` would then run.
- **Output budget.** 1024 tokens per call is short for a reasoning model. 2048 is worth a run
  before any comparison.
- **Sample size.** The Terminal-Bench smoke is one attempt on 10 tasks. Any comparison needs the
  same model, the same tasks, and several attempts per task.

## Reproduce

```bash
docker run -d --name sophon-llama --gpus all -p 127.0.0.1:18434:8080 \
  -v "<models-dir>:/models:ro" ghcr.io/ggml-org/llama.cpp:server-cuda \
  -m /models/NVIDIA-Nemotron-3-Nano-4B-Q4_K_M.gguf --host 0.0.0.0 --port 8080 \
  -c 32768 --parallel 1 -ngl 99 --jinja --alias nemotron-4b
SOPHON_LM_STUDIO_HOST=http://127.0.0.1:18434/v1 uv run sophon-cli eval-agent \
  --tasks smoke --attempts 3 --backend lmstudio --model nemotron-4b
```

The Terminal-Bench command is in [the integration doc](../integrations/terminal-bench/README.md#run-sophon-with-a-local-model),
with the model network from the section above it.
