# Agent task-suite eval

The agent eval runs a fixed set of small tasks through one fixed model, several times each,
and reports pass rate, rounds, tool calls, tokens and time. It answers one question: does a
harness change make the agent solve more tasks, or the same tasks cheaper? Keep the model and
the task set fixed, change one harness part at a time, and compare reports.

It is separate from `/eval model` (a benchmark of the model alone) and `/eval rag` (retrieval).

## Run it

Headless, for scripts and CI:

```bash
uv run sophon-cli eval-agent --model qwen2.5-coder-7b --tasks smoke --attempts 3
```

From the chat, on the session's local model (see [Limits](#limits)):

```text
/eval agent            smoke subset, 3 attempts per task
/eval agent all 2      all tasks, 2 attempts each
/eval agent bugfix-pagination,read-package-version 5
/eval agent smoke 3 advisor=anthropic:NAME
```

Flags for `sophon-cli eval-agent`:

| Flag | Default | Meaning |
| --- | --- | --- |
| `--model NAME` | required | Model name as the server lists it. |
| `--backend` | `lmstudio` | `lmstudio` or `ollama`. |
| `--tasks` | `smoke` | `smoke`, `all`, or comma-separated ids. |
| `--attempts N` | `3` | Attempts per task. |
| `--temperature`, `--top-p`, `--max-new-tokens` | `0.0`, `1.0`, `2048` | Sampling, recorded in the report. The token limit is explained in [Output token limit](headless-run.md#output-token-limit). |
| `--sandbox` | `workspace-write` | Sandbox profile for shell commands. |
| `--root-create` | `allow` | `strict` or `allow`: whether a command may create plain new entries at the workspace root. The default allows it; where the route cannot keep it (Landlock alone) the run goes strict with a notice, unless `allow` is typed here, which is then an error. `--root-create strict` goes back to strict. See [sandbox.md](../direction/sandbox.md). Recorded in the report as `sandbox.root_create`. |
| `--command-timeout-s` | `120` | Limit for one shell command. |
| `--keep-workdirs` | off | Keep each attempt's folder for inspection. |
| `--advisor PROVIDER:MODEL` | off | Advisor for every attempt, a hosted API. See [Advisor](#advisor). |
| `--hooks FILE` | off | A hooks file every attempt runs. The only hooks file read. See [Hooks](#hooks). |
| `--write-tool on\|off` | `SOPHON_TASK_WRITE_TOOLS`, else off | Offer the `write_file` tool, which writes a whole file under the project rules. See [task-mode write_file](../integrations/task-write-file.md). Recorded in the report as `harness.write_tool`. |
| `--fail-below RATE` | off | Exit 1 when the pass rate (0 to 1) is below `RATE`. |
| `--list` | off | Print the tasks and their budgets, then exit. |
| `--tasks-dir`, `--out-dir` | `data/agent_tasks`, `data/exps/agent` | Override the folders. `SOPHON_AGENT_TASKS_DIR` and `SOPHON_AGENT_EVAL_OUT_DIR` do the same. |

Exit codes:

| Code | Meaning |
| --- | --- |
| `0` | The suite ran. Failed tasks are in the report, not an error. |
| `1` | `--fail-below` was given and the pass rate is under it. |
| `2` | Usage or setup error: bad flags, unknown task id, missing task folder. |
| `3` | At least one attempt failed for infrastructure reasons (server down, sandbox unavailable, harness crash). Its pass rate is not a model result. |

Each run writes a folder under the output root, named by time, backend and model:

```text
data/exps/agent/20261224T093015Z_lmstudio_qwen2.5-coder-7b/
  results.json              the full report: harness spec, suite totals, per task, per run
  transcripts/<task>-<n>.jsonl   every message of one attempt, secrets redacted
```

The terminal shows one line per attempt and a table. `results.json` is the record to keep.

## What a number means

Every report carries the harness under test. Two reports are comparable only when this block
matches, except for the field you changed.

| Field | Where it comes from |
| --- | --- |
| Model and sampling | `--backend`, `--model`, temperature, top-p, max new tokens |
| Sophon commit | `git rev-parse HEAD` in the checkout that ran the suite (null outside git) |
| Tools | `shell_pwd`, `shell_cd`, `shell_ls`, `shell_read`, `shell_exec`, and `write_file` when `--write-tool on`. Editor writes are not offered: they need a human to accept a changeset. |
| Allow rules | Calls that run without a prompt: the five shell tools, and `write_file` when its switch is on. Each `shell_exec` still passes the circuit breaker and the sandbox; each `write_file` still passes the write policy. |
| Write tool | `enabled`, and `max_bytes` (the cap per call, `null` when off) |
| Sandbox | Profile name, shell backend, network setting, command timeout, checker timeout |
| Task budgets | `max_rounds` and `timeout_s` per task |
| System prompt | SHA-256 prefix. The prompt is fixed in `src/eval/agent/attempt.py`. |
| Task suite | Number of tasks and a digest of their files |
| Advisor | Provider, model and caps when the suite names one (`--advisor`, or `advisor=` in `/eval agent`). `null` when off. `SOPHON_ADVISOR` is never read by the eval. |
| Hooks | SHA-256 of the hooks file, and each hook's event, matcher, timeout and failure rule. Commands are not recorded. `null` and `[]` when no file is named. |

Nothing asks for approval. A call the harness would prompt for is denied, and the run counts
the denial. The eval never reads a `.sophon/harness.yaml` from the workdir: its policy is in
code (`src/eval/agent/tools.py`), so a task cannot relax it.

### Per run

| Field | Meaning |
| --- | --- |
| `passed` | The checker exited 0. A timed-out attempt is not graded and fails. |
| `stop_reason` | `completed`, `max-rounds` (the round budget ran out and the model was asked for a final answer), `timeout`, `truncated` (the last reply was still cut off by the token limit after its continuations; the checker still grades the state), or `error`. |
| `infra_error` | The backend, the sandbox or the harness failed. Infrastructure failures count as failed attempts in the pass rate, and are also reported on their own. |
| `rounds` | Tool-loop rounds that ran tool calls. |
| `tool_calls`, `invalid_tool_calls` | All calls, and calls with an unknown tool name or arguments that do not match the schema. |
| `permission_denials` | Calls the harness refused without a prompt. |
| `model_calls` | Completions requested, including the final answer after the round budget. |
| `input_tokens`, `output_tokens`, `tokens_estimated` | Summed from each completion. If a backend reports no counts, they are estimated from text and the flag is set. These are the model under test only. |
| `advisor_calls`, `advisor_input_tokens`, `advisor_output_tokens` | The advisor's completed calls and the tokens they reported. Zero when no advisor ran. Kept apart from the fields above. |
| `hook_runs`, `hook_blocks` | Hook runs in the attempt, and how many blocked a call or a reply. A blocked call is also a permission denial. |
| `wall_s` | Wall time for the attempt, model calls and checker included. |
| `check_exit`, `error` | Checker exit code and redacted output tail; the error text when the attempt did not finish. |

### Per suite

- **Pass rate**: passed attempts over all attempts. The interval is a 95% Wilson interval over
  all attempts. Attempts on one task are not independent, so treat the interval as optimistic.
- **Tokens and seconds per solved task**: all spend, including failed attempts, divided by the
  passed attempts. Harness changes at a fixed model show up here more than in pass rate.
- **Infra error rate** and **invalid call rate** (invalid calls over all tool calls).
- Per task: attempts, passes, mean rounds, invalid calls, tokens and time per solved attempt.

## Advisor

The advisor is the route in [energy.md](../direction/energy.md#advisor-route-opt-in): a model with no tools that is asked for a short plan or correction at fixed checkpoints. In the eval it is opt-in per suite, so a report says whether it ran.

- **Named by the suite, not the environment.** `--advisor PROVIDER:MODEL` or `advisor=PROVIDER:MODEL` names it. `SOPHON_ADVISOR` and `/energy advisor` do not reach an eval run, so a run with the same flags always has the same advisor. It must be a hosted API with a key in `.env`. A local model is refused.
- **One budget per attempt.** Each attempt is one session, so the session cap (`SOPHON_ADVISOR_MAX_SESSION`, default 8) applies per attempt and the turn cap per turn, as in the chat.
- **Spend is ledgered.** Advisor calls are written to the spend ledger under the sophon checkout, not under the attempt's folder, which is removed. The energy caps apply to them.
- **Kept out of the model totals.** The advisor's tokens are not in `input_tokens`, `output_tokens` or `tokens per solved`. They are reported as `advisor_*`, so a comparison shows both.

To compare with and without the advisor, run the same suite twice with the same model, tasks, attempts and sampling, changing only the advisor flag. The two `harness` blocks differ in `advisor` and nothing else. Compare pass rate first, then tokens per solved plus the advisor's tokens. A single pass-rate difference over a few attempts is within the interval; read it with the Wilson interval.

## Hooks

A suite runs hooks only when it names a hooks file with `--hooks FILE`. That file is the only hooks file the attempt reads. The user's `~/.sophon/hooks.yaml` and the repo's `.sophon/hooks.yaml` are not read, so a result does not depend on a developer's own hooks. The file's SHA-256 and each hook's event, matcher and failure rule go in the spec. The commands do not, since they may carry secret-shaped arguments.

- **Run:** `PreToolUse` (the gate, before the rules; a block is a permission denial), `PostToolUse` (its context goes to the model after the result) and `Stop` (a block continues the turn, within the round budget).
- **Not run:** `SessionStart` and `UserPromptSubmit`. The instruction is the task, and it is fixed.
- **Commands** run in the sandbox that `--sandbox` names, as chat hooks run in the session's profile. `full` runs them unconfined.
- **Sandbox refusals** end the result with one `harness: sandbox rule ...` line naming the rule and the working alternative. The root-create line appears only when strict is in effect (`--root-create strict`, or a route that falls back to it). After three refusals on the same path in one attempt, a write that the sandbox would refuse again is not run: the model gets the refusal, and a `refusal` guard event is logged. An overwrite of an existing file still runs.
- **Writing files** has no editor tool in task mode. The system prompt tells the model to write multi-line files with `cat > path <<'EOF'`, and that `sed -i` at the project root needs a temp file, so it works there only when the sandbox allows new root entries (`root_create`).
- **Compare** with and without `--hooks`, on the same model, tasks and attempts. A hook that blocks a call the task still passes is a finding about the hook. `hook_blocks` shows how often it fired.
- `/eval agent` in the chat runs no hooks. Named hooks are a command-line suite setting, the same as `--advisor` is for the advisor route.

## Task format

A task is one YAML file in `data/agent_tasks/`. The file name is the task id.

```yaml
id: bugfix-pagination        # lowercase letters, digits, hyphens; must equal the file name
kind: bug-fix                # file-edit | bug-fix | shell-data | refactor | read-only
smoke: true                  # part of the smoke subset; keep about one per kind
description: Keep the partial last page when splitting a list
instruction: |               # what the agent is asked to do; it is the only prompt the task has
  The tests in test_paging.py fail. Fix paging.py so every test passes.
budget:                      # optional; defaults are 12 rounds and 300 seconds
  max_rounds: 12
  timeout_s: 300
fixture:                     # files written into a fresh workdir before the attempt
  paging.py: |
    def pages(items, size): ...
checker: |                   # Python source; exit 0 passes
  import subprocess, sys
  r = subprocess.run([sys.executable, '-m', 'unittest', 'discover', '-p', 'test_*.py', '-q'])
  sys.exit(r.returncode)
reference: |                 # the complete end state of a correct run (see below)
  ...
```

Rules the loader enforces:

- Fixture and reference paths are relative and stay inside the workdir.
- `kind` is one of the five kinds above, and `smoke` is `true` or `false`.
- `max_rounds` is at least 1, and `timeout_s` is positive.

Rules for checkers:

- A checker decides from the workdir state only. It never reads what the agent said.
- It runs as `python -I checker.py` with the workdir as its current folder. The source lives
  outside the workdir, so the agent cannot edit it. Exit 0 passes; any other exit, a crash, or a
  timeout fails.
- A checker that runs tests must also check that the test files were not edited, or the agent
  can pass by changing the tests. The committed bug-fix checkers hash the test file for this.
- A read-only task checks that the project is unchanged, not just the answer.
- An answer file the instruction names at the workdir root goes in the fixture, empty if need
  be. The fixture entries from earlier fixes stay: they are harmless. The default `--root-create
  allow` lets the agent create a new root file on bubblewrap with Landlock, so the fixture is no
  longer needed for that route. On Landlock alone the default runs strict and the fixture is still
  what keeps the answer file writable (see [sandbox-workflows.md](sandbox-workflows.md)).
- Use exact or normalised comparisons. Do not check for a substring, which a wrong answer can
  contain.

`reference` is the end state after a correct run: every file that should exist, with the
fixture changes applied. Tests use it to check that the checker passes a correct run and fails
the untouched fixture. The runner never shows it to the model.

## Add a task

1. Pick a kind and write a real, small problem. Prefer one that comes from a failure you have
   seen, and make sure two people would agree on its verdict.
2. Create `data/agent_tasks/<id>.yaml` with the fields above. Keep fixtures to a few files.
3. Write the checker first. Run it against the fixture and against `reference`: it must fail
   the first and pass the second.
4. Run the task-set test:

   ```bash
   uv run --with pytest pytest -q tests/test_agent_eval_task_set.py
   ```

5. Mark `smoke: true` only if the smoke subset needs a task of that kind, and keep it to five.
6. After a real run, open the transcripts of a few attempts. Check that a failure is the agent's
   fault and not a checker that expects one spelling. Fix the checker before trusting the number.

## Results cache

A finished `smoke` or `all` run is also kept per model and quantization, in
`.sophon/agent-eval-cache.json` under the project root. The file is local to the machine and
ignored by git. Each entry holds the latest result of each suite, with the harness spec that
run recorded (`harness` in `results.json`). A new run of the same suite replaces the old one.

- The quant is read from the model name, the way `/setup` labels a server model (`q4`, `q8`
  or `server-gguf`). Two quantizations of one model are two entries.
- A run with any infrastructure error is not kept, and the line says so.
- Other selectors (`bugfix-pagination,...`) are not kept, because they are not a suite.
- A damaged cache file is reported and left as it is. Move it aside to start over.

### Tool-call probe

A second, faster check goes into the same entry as `probe`. It makes five single model calls
(`src/eval/agent/probe.py`), each asking for one shell tool (`shell_pwd`, `shell_ls`,
`shell_read`, `shell_exec`, `shell_cd`), and grades the first tool call:

- **parse-valid**: the arguments are a JSON object that fits the tool's schema, and the tool exists.
- **correct-tool**: the call names the tool the request asks for.

It takes seconds per model, where the smoke set takes minutes. It does not replace the smoke set:
a model can call the right tool with the right arguments and still fail the task. A probe with a
failed call is not kept.

### Used by /setup

`/setup` reads the cache. For each local LM Studio or Ollama candidate it shows two more columns
next to speed and context: `pass` (the smoke pass rate) and `valid` (the probe's tool-call
validity). A candidate without a result shows `-`.

- **Ranking.** Local before download, then known size, as before. Within those, a model with a
  measured result ranks above one without, then the higher smoke pass rate, then the higher
  validity, then the old speed and context score. With no cache, the order is the old order.
- **`/setup measure`** runs the probe and the smoke set (3 attempts per task) on the top three
  listed local models that have no smoke result, and caches each one. It runs on the server the
  model is listed on and does not switch the session's model. The first run can take a long
  time, because each candidate runs 15 smoke attempts.
- **Hugging Face candidates** are not measured: each quant would need its own load. They keep
  the old order.

## Limits

- **Local servers only.** `lmstudio` and `ollama` are wired. Hugging Face in-process models
  and API backends are not: the first needs a model loaded in the process, and the second
  spends money, so each needs its own decision.
- **Shell is the default way to write files.** The eval has no editor tools. With `--write-tool on`
  a task can write whole files with `write_file`; otherwise tasks are written around `shell_exec`.
- **Network is not isolated.** `workspace-write` confines writes to the workdir (bubblewrap on
  Linux, Seatbelt on macOS). Shell commands can still reach the network, so tasks must not need
  it.
- **The unit tests use a scripted backend.** They check the runner, the checkers and the
  accounting. No model runs in CI. A smoke run needs a local server and is run by hand.
- **Metrics come from the chat loop, not the event log.** The per-run numbers are read from
  the completion results and the tool loop. The session event log (`SOPHON_EVENT_LOG`, schema in
  `docs/reference/event-log.md`) is merged, and it can fill the same `RunRecord`. Switching the
  source is a follow-up; the `UsageMeter` interface stays as it is.
- **No pass^k yet.** The report gives pass rate over attempts. Reliability across repeated
  attempts of the same task (pass^k) is a follow-up.

## Files

| Path | Role |
| --- | --- |
| `src/eval/agent/task.py` | Task format, loader, selector |
| `src/eval/agent/workdir.py` | Fresh workdirs, checker runner |
| `src/eval/agent/tools.py` | Fixed tool set, harness policy, executor |
| `src/eval/agent/metrics.py` | `UsageMeter` and `RunRecord` |
| `src/eval/agent/attempt.py` | One attempt: run the tool loop, grade the state |
| `src/eval/agent/report.py` | Aggregation, `results.json`, table |
| `src/eval/agent/runner.py` | Suite runner, transcripts, harness spec |
| `src/eval/agent/cli.py` | `sophon-cli eval-agent` |
| `src/eval/agent/slash.py` | `/eval agent`, and the `advisor=` token |
| `src/eval/skills/` | Skill drafts: writer, paired re-test, verifier ([skill writer](skill-writer.md)) |
| `src/eval/agent/results_cache.py` | Measured results per model and quant, `.sophon/agent-eval-cache.json` |
| `src/eval/agent/probe.py` | Tool-call probe: five scripted requests, parse-valid and correct-tool rates |
| `src/cli/setup_measure.py` | `/setup measure`: probe and smoke on the top local candidates without a result |
| `src/cli/setup_recommend.py` | `/setup` ranking, measured columns, cache read |
| `data/agent_tasks/` | The task set |
