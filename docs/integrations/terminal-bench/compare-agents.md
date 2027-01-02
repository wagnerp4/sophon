# Compare Sophon with other agents

`compare_agents.py` runs Sophon, Terminus 2, OpenCode and, if you ask for it, Pi on the same [Terminal-Bench](README.md) tasks with the same local model. It answers one question: with the model fixed, does Sophon solve more or fewer tasks than the others?

## Set up a Mac

You need Docker Desktop, [Ollama](https://ollama.com) and [uv](https://docs.astral.sh/uv/). Give Docker at least 6 GB of memory: each task gets 4 GB. Run this from the root of the repo:

```bash
git pull
uv venv -p 3.12 ~/sophon-tb/harbor-venv
uv pip install --python ~/sophon-tb/harbor-venv/bin/python harbor==0.31.0

ollama pull gemma4:26b
printf 'FROM gemma4:26b\nPARAMETER num_ctx 65536\n' > /tmp/Modelfile
ollama create gemma4-26b-bench -f /tmp/Modelfile
```

The copy with its own `num_ctx` is needed. The agents use Ollama's OpenAI-style address, which has no field for the context size, and Ollama cuts a prompt that is too long without an error.

## Run it

```bash
compare() { ~/sophon-tb/harbor-venv/bin/python integrations/terminal_bench/scripts/compare_agents.py "$@" --model gemma4-26b-bench; }

compare check     # Docker, the model, and the real context size
compare oracle    # the reference solutions, without a model
compare smoke     # one task with every agent
compare run       # all tasks with every agent
compare report    # the table so far, also while it runs
```

- **Time.** One trial runs at a time and may take 30 minutes. With 10 tasks and 3 agents, the agents can use up to 15 hours, plus setup and grading. Start it in the evening with the power cable in. The script keeps the Mac awake, but not with the lid closed.
- **Stop and carry on.** Press Ctrl+C, then start the same step again. Finished trials are kept.
- **Look at the smoke result before the long run.** Every agent should show tokens and no exception. Solving the task is not needed.
- **If the Mac starts to swap,** use a smaller context for everyone: a new model copy, and the same number with `--context`. Delete the smoke and run folders in `~/sophon-tb/compare` first, because a job that exists keeps its old settings.

Results are in `~/sophon-tb/compare/`.

## What is the same for every agent

| Setting | Value | Flag |
| --- | --- | --- |
| Model and server | the same model, one request at a time | `--model` |
| Context | 65,536 tokens | `--context` |
| Output per model call | 8,192 tokens | `--max-output` |
| Time per task | 30 minutes; Sophon ends itself up to 100 seconds earlier, as it always does before a limit | `--timeout-s` |
| Turns | no practical limit | |
| Container | 2 CPUs, 4 GB | |
| Temperature | 0, except Pi, whose adapter has no setting for it | |

Sophon runs with its `write_file` tool on, which is off by default. OpenCode and Pi are pinned to one version in the script.

## The tasks

The 10 tasks were chosen by rule before any result was seen: easy or medium, an expert estimate of 30 minutes or less, 1 CPU, 2 GB, and a time limit of 30 minutes or less. All 3 easy tasks that fit are in, and 7 of the 22 medium ones, drawn with a fixed seed. The earlier 10 tasks included some of the hardest ones, and no agent solved any.

A run uses only the tasks whose reference solution passes on your computer. All task images are built for Intel processors, so a Mac with Apple silicon emulates them, and some may not work there.

## How to read the result

- **The score is not a leaderboard score.** The tasks are easier than the full set.
- **Ten tasks show only a large difference.** One or two tasks more or less is noise. Use `--attempts 3` for a closer look; it takes three times as long.
- **"Not graded" is not a failure of the agent.** Look at the trial's `exception.txt` and run it again.

## Another model server

Pass `--host-url` for the address on this computer and `--container-url` for the address inside a container. For the llama.cpp container from [the main page](README.md#serve-the-model-where-the-task-containers-can-reach-it), add `--compose` with the overlay file.
