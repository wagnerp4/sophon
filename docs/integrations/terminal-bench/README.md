# Terminal-Bench 2 with Harbor

Sophon runs on [Terminal-Bench 2.0](https://github.com/harbor-framework/harbor) through
[Harbor](https://github.com/harbor-framework/harbor). For each trial Harbor starts a Docker
container, Sophon installs itself there, one non-interactive `sophon-cli run` does the task, and
Harbor's verifier grades the result. The adapter is [`integrations/terminal_bench/`](../../../integrations/terminal_bench/)
(package `sophon_tb`, agent `sophon_tb.agent:SophonAgent`). Harbor is a tool for running the
benchmark, not a Sophon dependency.

Only local backends are reachable (`lmstudio`, `ollama`). A cloud model name fails the trial before
Sophon starts.

## Prerequisites

- Docker. Verified on Docker Desktop with WSL2 (Harbor 0.31.0, Terminal-Bench `terminal-bench@2.0`).
- Harbor 0.31.0 needs Python 3.12. Keep its venv outside the repo:

  ```bash
  uv venv -p 3.12 ~/sophon-tb/harbor-venv
  uv pip install --python ~/sophon-tb/harbor-venv/bin/python harbor==0.31.0
  export HARBOR=~/sophon-tb/harbor-venv/bin/harbor
  ```

- For a real model: LM Studio or Ollama on the host. Under Docker Desktop, containers reach the host
  as `host.docker.internal`. Check the endpoint from a container before a run:
  `docker run --rm alpine wget -qO- http://host.docker.internal:1234/v1/models`.

Check the setup first with `docker info` and `$HARBOR --version`.

## Run the oracle (no model)

The oracle runs Terminal-Bench's reference solutions. It separates infrastructure failures from
agent failures, so run it before any agent run:

```bash
$HARBOR run -d terminal-bench@2.0 -a oracle -l 2 -n 1 -o ~/sophon-tb/jobs -y --job-name oracle-smoke
```

Every oracle trial should score `1.0`. A failing oracle trial is an infrastructure problem, not an
agent result. Drop `-l 2` for the full set.

## Dry run with a scripted model (no model)

`scripts/fake_openai.py` answers one `shell_exec` call and then "dry run complete". It checks
install, run, logs and token reporting. It does not measure anything. Start it, then:

```bash
python3 -I integrations/terminal_bench/scripts/fake_openai.py &   # port 18111
PYTHONPATH=integrations/terminal_bench $HARBOR run -d terminal-bench@2.0 \
  -a sophon_tb.agent:SophonAgent -m lmstudio/fake-model \
  -i adaptive-rejection-sampler -l 1 -n 1 -o ~/sophon-tb/jobs -y --job-name sophon-dry \
  --ae SOPHON_LM_STUDIO_HOST=http://host.docker.internal:18111/v1 --ak max_rounds=3
```

The trial should finish with the agent status `completed`. The reward is expected to be `0`.

## Serve the model where the task containers can reach it

Under Docker Desktop, a model server on the Windows or WSL side is not reachable from task
containers. The run used a llama.cpp server container on a dedicated Docker network instead. The
task containers join that network, so the model stays off the LAN and off the host ports:

```bash
docker network create sophon-model
docker run -d --name sophon-llama --gpus all -p 127.0.0.1:18434:8080 \
  -v "<models-dir>:/models:ro" ghcr.io/ggml-org/llama.cpp:server-cuda \
  -m /models/<model>.gguf --host 0.0.0.0 --port 8080 -c 32768 --parallel 1 -ngl 99 --jinja
docker network connect sophon-model sophon-llama
```

The overlay below attaches each task's `main` service to that network. Pass it with
`--extra-docker-compose`, and set `--ae SOPHON_LM_STUDIO_HOST=http://sophon-llama:8080/v1`:

```yaml
services:
  main:
    networks:
      - default
      - sophon-model
networks:
  sophon-model:
    external: true
    name: sophon-model
```

Use `--parallel 1` with one trial at a time (`-n 1`). The server runs one slot, so concurrent
trials queue behind each other and their timings are not comparable. Publishing port 8080 failed
on this Docker Desktop setup, so 18434 was used on the host.

## Run Sophon with a local model

```bash
PYTHONPATH=integrations/terminal_bench $HARBOR run -d terminal-bench@2.0 \
  -a sophon_tb.agent:SophonAgent -m lmstudio/<model-id-as-lm-studio-lists-it> \
  --ae SOPHON_LM_STUDIO_HOST=http://host.docker.internal:1234/v1 \
  --ak max_rounds=30 --ak timeout_s=1200 \
  --override-cpus 4 --override-memory-mb 8192 \
  -n 1 -o ~/sophon-tb/jobs -y --job-name <run-name>
```

For Ollama use `-m ollama/<model>` and `--ae OLLAMA_HOST=http://host.docker.internal:11434`.

The `-m` value picks the backend: `lmstudio/` or `ollama/` as a prefix, or a bare name that goes to
LM Studio. Names starting with a cloud provider (`openai/`, `anthropic/`, ...) are refused.

### Agent options (`--ak`)

| Option | Default | Meaning |
| --- | --- | --- |
| `max_rounds` | `10` | Tool rounds before a final answer is forced. |
| `timeout_s` | `900` | Wall-clock budget for the run inside the container. Keep it below Harbor's agent timeout. |
| `command_timeout_s` | `120` | Per shell command. |
| `request_timeout_s` | the trial budget (`timeout_s`) | Cap on one model request. Left at the default, a request may use all the time the trial has left, less the run's final-report margin. The backend's env override (`SOPHON_LM_STUDIO_TIMEOUT_S`, `OLLAMA_CHAT_TIMEOUT_S`) still caps it. See [per-request timeout](../../reference/headless-run.md#per-request-timeout). |
| `context_length` | `32768` | The model's context window. An over-full turn cuts older tool results, then stops with status `overflow`. |
| `completion_checks` | `2` | Checklist turns before a final answer is accepted; `0` turns them off. See [completion checks](../../reference/headless-run.md#completion-checks). |
| `max_new_tokens` | `2048` | Per model call. |
| `temperature`, `top_p` | `0.0`, `1.0` | Sampling. |
| `sandbox_profile` | `full` | Sandbox for shell tools. `full` means no confinement inside the container, because the container is the boundary. |
| `workdir` | `/app` | Folder the shell tools start in and stay in. |
| `write_tool` | `false` | Offer the `write_file` tool (`--ak write_tool=true`). The adapter always passes `--write-tool on` or `off`, so the container never reads a default of its own. See [task-mode write_file](../task-write-file.md). |
| `sophon_src` | this checkout's `src/` | Host path to Sophon's `src/` folder to copy into each container. |

The run allows the five eval rules (`shell_exec`, `shell_pwd`, `shell_cd`, `shell_ls`,
`shell_read`). There are no prompts, so anything else is denied.

## Compare with other agents

To run Sophon, Terminus 2, OpenCode and Pi on the same tasks with the same local model, see [Compare Sophon with other agents](compare-agents.md).

## Smoke and full runs

- Smoke: 10 tasks, 1 attempt: add `-l 10 -k 1`. `-l 10` takes the first 10 tasks Harbor lists, which
  is not a stratified sample. To pick tasks, use `-i <glob>` (repeatable) instead.
- Baseline: all 89 tasks, 3 attempts: no `-l`, add `-k 3`. That is 267 trials.

Use the same resource limits and the same concurrency for every run you compare. Resource limits
alone moved scores by about 6 points (EVAL-8), so record the values with each result. The
`--override-cpus 4 --override-memory-mb 8192` above is an example, not a tuned value. Do not start
the full run without a budget for the model.

## What to report per run

Harbor writes `result.json` per job, and `agent/sophon-result.json` per trial.

- **pass@1** and the **mean over attempts**, with intervals (a 3-attempt run gives 3 values per task).
- **Tokens and cost per solved task.** Local backends report tokens and no cost (`cost_usd` is
  `null`). Report tokens per solved task, and say cost is not applicable.
- **Wall time:** median per trial and total.
- **Infrastructure error rate:** trials that Harbor marks as exceptions. Sophon's own failures
  (exit code 3, the backend or sandbox failed) also end the trial as an agent error, so report them
  separately from Harbor and Docker errors. Oracle failures are infrastructure failures.
- **Harness spec:** model id and quantization, Sophon revision (the `agent_info.version` field, with
  `+dirty` when the checkout had local changes), Harbor version, dataset version, sandbox profile,
  `max_rounds`, timeouts, allowed rules, CPU and memory limits, concurrency and the command line.

## Logs per trial

All under the trial's `agent/` folder:

| File | Content |
| --- | --- |
| `sophon-events.jsonl` | The session event log (`session.start`, `turn.*`, `model.*`, `tool.call`, ...). |
| `sophon-stream.jsonl` | The same events followed by the result object as the last line. |
| `sophon-result.json` | The final result object: status, exit code, tokens, rounds, tool calls, denials. |
| `sophon-stderr.txt` | Python errors from `sophon-cli run`, such as an import crash. Read it first when a trial has no result. |
| `setup/` | Output of the install and setup steps. |

A run that exits 1 with an empty stream, or exits 0 with no result, fails the trial. Exit 1 is a
budget stop only when the stream holds a result, so a crash is no longer recorded as a clean run.
The launcher runs Python with `-P`, so a task's own `eval.py` or `utils.py` in the working folder
cannot shadow Sophon's packages. It also does not inherit the task's `PYTHONPATH`, so a task module
cannot shadow a dependency such as `yaml`.

## Tests

The command, parsing and install-script tests need no Harbor or Docker, and run in CI (`tests/`).
The install tests run the real setup script under bash with stub interpreters, to check which
Python it picks and the uv fallback:

```bash
uv run --with pytest pytest -q tests/test_terminal_bench_command.py tests/test_terminal_bench_install.py tests/test_terminal_bench_agent.py tests/test_terminal_bench_compare.py
```

The agent tests need Harbor (Python 3.12) and skip without it:

```bash
~/sophon-tb/harbor-venv/bin/python tests/test_terminal_bench_agent.py
```

## Limits

- Local backends only. Cloud APIs need their own decision under the `/energy api` regime.
- The container runs Sophon with no sandbox layer. The container is the boundary.
- Setup builds Sophon's venv from the first Python 3.11+ on the image's PATH, trying `python3.13`,
  `python3.12`, `python3.11`, then `python3`. A 3.10 `python3` next to a 3.11 interpreter is fine.
  If none qualifies, setup installs uv (pinned to 0.13.9, from astral.sh) and uv's managed Python
  3.12 (from GitHub). Setup also needs network access to PyPI for `python-dotenv` and `pyyaml`.
- Sophon's headless run is one prompt, one session, and no resume. See
  [headless run](../../reference/headless-run.md).
- A 10-task smoke with a real model (Nemotron 4B, Q4_K_M, local llama.cpp) has run. Its pass rate
  and failure modes are in [the results](../../results/nemotron-4b-first-runs.md). The sample is too
  small to compare harness changes. Use a fixed model and a larger task set for that.
