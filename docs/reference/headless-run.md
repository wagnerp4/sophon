# Headless run (`sophon-cli run`)

`sophon-cli run` runs one agent task to completion in a project folder, with no TUI and no
approval prompts. It is the entry point for scripts, CI, and the planned Terminal-Bench 2 adapter. Hooks are not part
of this command; their design is a separate direction note.

It uses the same tool loop, shell tools and session event log as the chat. It does not use the
eval's task fixtures or checkers: the run ends when the model stops calling tools.

## Run it

```bash
uv run sophon-cli run --model qwen2.5-coder-7b \
  --workdir ~/src/myproject --sandbox-profile workspace-write \
  --allow shell_exec \
  --prompt "Fix the failing test in tests/test_pagination.py" \
  --output-format json
```

`--prompt -` reads the task text from stdin.

## Permissions

A run works through the shell tools and does not need `SOPHON_SHELL_TOOLS=1`: starting it is the
permission. With `SOPHON_SHELL_TOOLS=0` it ends at once with exit code 3.

There is no one to answer a prompt, so every call that the harness would ask about is denied.
The run takes its permissions only from the `--allow RULE` flags, and it does **not** read
`.sophon/harness.yaml`, so a run never depends on a developer's local approvals.

- Read-only shell tools (`shell_pwd`, `shell_cd`, `shell_ls`, `shell_read`) run without a rule.
- `shell_exec` is denied unless `--allow shell_exec` is given. Even with the rule, the circuit
  breaker still denies destructive commands, and the sandbox profile still confines the command.
- A denied call returns an error to the model and is counted in `permission_denials`. It does not
  stop the run.
- Hooks are the one other input. The user's `~/.sophon/hooks.yaml` and any `--hooks FILE` always
  load. The repo's `.sophon/hooks.yaml` loads only when the repo is trusted (`/rules trust` in
  chat). A `PreToolUse` hook can deny a call or allow it past the prompt. See [hooks](../hooks.md).

## Flags

| Flag | Default | Meaning |
| --- | --- | --- |
| `--prompt TEXT` \| `-` | required | Task text, or `-` for stdin. |
| `--model NAME` | required | Model name as the server lists it. |
| `--backend` | `lmstudio` | `lmstudio` or `ollama`. Cloud APIs are not offered here. |
| `--output-format` | `text` | `text`: the final message on stdout. `json`: one result object on stdout. `stream-json`: the session events as JSONL, then the result object as the last line. |
| `--max-rounds N` | `10` | Tool rounds before the model is asked for a final answer with no tools. |
| `--completion-checks N` | `2` | Checklist turns before a final answer is accepted, and one zero-action nudge if the model answers before any tool call. `0` turns both off. See [completion checks](#completion-checks). |
| `--timeout-s S` | `900` | Wall-clock budget for the whole run. See [per-request timeout](#per-request-timeout). |
| `--min-request-s S` | `60` | A model call is not started with less than this usable; the run ends `timeout`. |
| `--budget-margin-s S` | `30` | Time kept back from `--timeout-s` for the final write and report, so no call runs into it. |
| `--request-timeout-s S` | backend default (600) | Cap on one model request. Replaces the 600 s default; a backend's env override still bounds it. |
| `--context-length N` | `32768` | The model's context window. An over-full turn first cuts older tool results; if it still does not fit, the run stops with `overflow` before the next model call. |
| `--command-timeout-s S` | `120` | Per shell command. |
| `--max-new-tokens N` | `2048` | Per model call. See [Output token limit](#output-token-limit). |
| `--temperature`, `--top-p` | `0.0`, `1.0` | Sampling. |
| `--sandbox-profile NAME` | `workspace-write` | Sandbox profile for the shell tools. An unknown name is an error (exit 3). |
| `--workdir PATH` | `.` | Folder the shell tools start in and stay in. |
| `--allow RULE` | none | Allow a tool without asking, for example `shell_exec`. Repeatable. |
| `--write-tool on\|off` | `SOPHON_TASK_WRITE_TOOLS`, else off | Offer and allow the `write_file` tool, which writes a whole file under the project rules. A headless run has no one to ask, so the switch is what allows the call: with it off, a `write_file` call is denied. Recorded in the result as `run.write_tool`. See [task-mode write_file](../integrations/task-write-file.md). |

## Exit codes

| Code | Meaning |
| --- | --- |
| `0` | `completed`: the model stopped calling tools. |
| `1` | Stopped short: a budget (`max-rounds` or `timeout`), `truncated`: the last reply was still cut off by the token limit after its continuations, `unverified`: the model declared done without evidence after the completion checks, `overflow`: the turn did not fit the context window after trimming, or `malformed-call`: the last reply held a tool call that did not parse, and the retries ran out. The result still holds whatever the model produced. |
| `2` | Usage error: bad flags, empty prompt, missing `--workdir`. Nothing ran. |
| `3` | `error`: the backend failed, the sandbox profile did not resolve, or the shell is switched off. See `error` in the result. |

A denied call does not change the exit code.

## Per-request timeout

Each model call gets a request timeout that follows the run's budget. Before a call, the run takes
the time left in `--timeout-s`, keeps back `--budget-margin-s` for the final write and report, and
calls the rest the usable time:

- Usable time under `--min-request-s` (default 60 s): the call is not started. The run ends with
  status `timeout`, exit `1`, and the counts already made. A `run.budget` event (`kind: stop`)
  records it.
- Otherwise the request timeout is the smaller of the usable time and the backend's cap. The cap
  is the smallest of the backend's env override (`SOPHON_LM_STUDIO_TIMEOUT_S` for LM Studio,
  `OLLAMA_CHAT_TIMEOUT_S` for Ollama, and the same pattern for OpenAI-compatible, Anthropic and
  Gemini) and `--request-timeout-s`. With neither set, the cap is the backend's 600 s default.
- A call that runs into the budget's own limit ends the run as `timeout`, with its counts kept, and
  a `run.budget` event (`kind: cut`). A call that fails sooner, at the cap or from the server,
  is an error as before.

The env overrides stay upper bounds: a configured `--request-timeout-s` can lower a backend's
override, never raise it. In-process HF has no request timeout, so only the start check applies to
it. Interactive chat has no budget and keeps each backend's own timeout.

## Output token limit

Each model call sends `max_tokens` (Ollama: `num_predict`) set to `--max-new-tokens`, default
`2048`. The default was 1024 until the Nemotron 4B re-run (`/eval agent` smoke: 6/15 at 1024,
8/15 at 2048, with fewer truncated runs and fewer total tokens at 2048). Runs recorded at 1024 are
compared by passing `--max-new-tokens 1024` explicitly.

A reply that stops for length is not a final answer. The run asks the model to continue, up to two
times per turn. Each continuation is one more model call and does not count as a round. Calls in a
cut-off reply are not run. A reply still cut off after the continuations ends the run with status
`truncated` and exit code 1.

In a task run (`--completion-checks` above 0), a reply cut off while still reasoning, with no call
made, gets a shorter request: stop reasoning and emit the next tool call now. The event log's
`truncated` guard names the request used in its `detail` (`path=nudge` or `path=generic`).

## Tool call that does not parse

A reply that shows a tool-call marker but yields no call (for example a `</tool_call>` with no
opening tag) is not a final answer. It is not run, and the model is asked to send the call again
with the tool-call format and the tools offered. This happens at most two times per turn, and each
retry spends a round. When the retries run out the run ends with status `malformed-call` and exit
code 1.

## Result object (`--output-format json`)

One JSON object on stdout. `schema` is the result schema version, currently `1`.

```json
{
  "schema": 1,
  "status": "completed",
  "exit_code": 0,
  "final_message": "Fixed the off-by-one in paginate().",
  "error": null,
  "rounds": 2,
  "tool_calls": 3,
  "invalid_tool_calls": 0,
  "permission_denials": 0,
  "model_calls": 3,
  "tokens": {"input": 4120, "output": 388, "estimated": false},
  "cost_usd": null,
  "wall_s": 41.7,
  "event_log": "/home/me/.sophon/logs/events-9f1c….jsonl",
  "run": {
    "backend": "lmstudio",
    "model": "qwen2.5-coder-7b",
    "sandbox": "workspace-write",
    "workdir": "/home/me/src/myproject",
    "max_rounds": 10,
    "allow": ["shell_exec"]
  }
}
```

- `status` is one of `completed`, `max-rounds`, `timeout`, `truncated`, `unverified`, `overflow`, `error`.
- `completion_checks` is the number of checklist turns sent. `run.completion_checks_max` is the cap.
- `tokens.estimated` is `true` when the backend reported no token counts and they were estimated
  from the text.
- `cost_usd` is always `null` for the local backends. It is kept so a paid backend can fill it in
  later without a schema change.
- `event_log` is the path of the session's JSONL event log (see [event-log.md](event-log.md)),
  or `null` when `SOPHON_EVENT_LOG` is off. The log is written the same way as for the chat, so a
  run can be inspected with `read_events()`.
- `final_message` and `error` are redacted with the same rules as the event log.

## Event log

The run writes the same JSONL events as a chat session: `session.start`, `turn.start`, `tool.call`,
`tool.guard`, `turn.end`, `session.end`, plus the model spans. `SOPHON_EVENT_LOG` controls the file.

With `--output-format stream-json` the same lines also go to stdout, in order, as they are written.
The last line is the result object with `"type": "result"`, so a consumer reads until it sees that
line. Event lines carry `schema`, `seq`, `type` and the other fields of the
[event-log schema](event-log.md). Stream and file are independent: `SOPHON_EVENT_LOG=0` keeps the
stream and drops the file. A run that fails before its loop starts (an unknown sandbox profile)
prints only the result line.

## Measuring a change

`/eval agent` runs fixed tasks through the same loop and grades them with checkers. To check that a
change to this command or to the loop does not hurt agent results, run the smoke set before and
after the change, with the same model, and compare pass rates.

## Limits

- One run, one prompt. There is no resume and no multi-turn session.
- Subagent runs write no events of their own, as in the chat.
- No approval prompts, so a task that needs a non-allowed tool fails with a denial rather than
  waiting for a human.
- Local backends only. Cloud APIs need their own decision under the `/energy api` regime.

## Completion checks

A small local model often answers before it has acted, or says it is done without checking. In
task mode the loop does not take such an answer at once:

1. **Zero-action nudge.** A final answer with no tool call yet gets one short turn that asks the
   model to start with the tools. It is sent once per run.
2. **Checklist.** The first final answer after some tool calls gets one short turn: restate the
   deliverables, run the command or test that proves each one, and fix what is missing. The
   checklist is sent at most `--completion-checks` times.
3. **Accept or end.** A final answer is accepted as `completed` when the model made tool calls
   after the last checklist turn. When the cap is reached and the model still gives no evidence,
   the run ends as `unverified`, not `completed`.

Each decision is a `completion.check` event. The checks are for task mode only: interactive chat
does not use them.
