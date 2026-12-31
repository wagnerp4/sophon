# Session event log (JSONL)

Each chat session writes an append-only JSON Lines file: one JSON object per line, flushed before the next event is produced. It is the machine-readable record for agent task-suite evals, session resume, and trace export. The human text log (`tui.log`, `/log`) is unchanged.

## Switch and location

| `SOPHON_EVENT_LOG` | Effect |
| --- | --- |
| unset, `1`, `on`, `true`, `yes` | On. One file per session: `events-<session_id>.jsonl` in the chat logs directory (`sophon_chat_logs_dir()`, the same place as `tui.log`). |
| `0`, `off`, `false`, `no` | Off. No file is created. |
| any other value | On, written to that path. Sessions append to the same file; `session_id` tells them apart. |

`sophon-cli run --output-format stream-json` also writes every line to stdout; see [headless-run.md](headless-run.md). That stream is separate from this switch.

The default is on, as with `SOPHON_COMPACT`. Events hold full tool arguments and capped tool results, so turn it off where that is not acceptable.

## Full request capture

`SOPHON_EVENT_REQUESTS` is separate from the switch above and is **off by default**. When it is `1`, `on`, `true` or `yes`, each `model.request` also names the full request sent: its messages and its tool definitions. Without it, a request records counts only.

Each distinct message or tool definition is written once, as a `request.item` event (see below). A model call then lists the digests of the items it sent. A stable prefix (the same system prompt and history across turns, see the stable-prefix work) is therefore stored once, and a later call costs one short digest per message instead of the message again.

Size: every string is capped at 16,000 characters, as elsewhere in the log, so a long tool result or an image payload is cut and marked `[truncated: N chars omitted]`. A rebuilt request is exact except where a string was cut or a secret was masked. Capture has no total size cap: the file grows with the distinct content of the session. Leave it off for sessions you do not need to replay.

## Line format

```json
{"schema":1,"seq":4,"ts":"2026-12-24T10:03:11.402+00:00","session_id":"9f1c…","type":"tool.call","span_id":"a1b2…","parent_span_id":"77de…","data":{…}}
```

| Field | Meaning |
| --- | --- |
| `schema` | Integer schema version. Currently `3`. Bumped on rename, removal, or meaning change. Added fields and event types keep the version; schema 3 is the bump that adds the tool start, approval, run end and per-turn usage events and the `tool.call` `status` field, so readers can tell the new shape by it. |
| `seq` | Sequence number, starting at 1 for each session, incremented for every event in that session. |
| `ts` | UTC timestamp with milliseconds. |
| `session_id` | Random id, one per chat session. |
| `type` | Event type (below). |
| `span_id` | Id of the span this event opens or closes. Start and end events of one span share it. |
| `parent_span_id` | Enclosing span. Following it gives the tree. |
| `data` | Event payload. Redacted (below). |

## Span tree

```text
run  (session.start … session.end; span = session)
└── turn  (turn.start … turn.end)
    ├── model call  (model.request … model.response)
    ├── tool call   (tool.start … tool.call, same span; a guard stop is a single tool.call)
    ├── approval    (approval.request … approval.decision, same span; parent = the tool call that asked)
    ├── compaction  (compaction; single event, parent = turn, or run for /compact now)
    ├── context.trim      (single event, parent = turn; older tool results elided in the turn)
    ├── context.overflow  (single event, parent = turn; the turn stopped before a model call)
    ├── context.sections  (single event, parent = turn; interactive only, at turn end)
    ├── turn.usage        (single event, parent = turn; tokens, rounds, time and spend at turn end)
    └── subagent  (subagent.start … subagent.end; parent = the tool call that started it)
        └── turn  (the child's turn: model calls, tool calls, and nested subagents, as above)
```

A compaction's summary request is itself a model call under the same turn.

A `tool.call` event carries the span id that its own subagent (if any) names as parent. Because `tool.call` is written when the call returns, the child's events appear in the file before it. Read the tree by `parent_span_id`, not by file order.

The run ends with one `run.end` event, after the last turn and before `session.end` in headless runs (see [run.end](#runend)).

## Event types

### `session.start`

Span: run. Emitted once when the session is ready.

| `data` field | Meaning |
| --- | --- |
| `sophon_version` | Package version, or `null` when not installed as a package. |
| `commit` | `git rev-parse HEAD` in the project root, or `null` when unavailable. |
| `cwd` | Working directory at start. |
| `project_root` | Sophon project root. |
| `python`, `platform` | Interpreter version and `sys.platform`. |
| `config` | `backend`, `model`, `max_new_tokens`, `temperature`, `top_p`, `tool_max_rounds`, `sandbox_mode`, `sandbox_profile`, and `env`: every `SOPHON_*` variable with secret values masked. |

### `session.end`

Span: run. `data.turns` counts turns started in the session. Emitted by the close path; a crash skips it, and readers should treat a missing `session.end` as an unclean exit.

### `turn.start` / `turn.end`

Span: turn. `turn.end.data`: `outcome` (`ok`, `cancelled` for Ctrl-C, or `error:<ExceptionType>`), `messages_added`, `elapsed_s`. Generation that fails inside Sophon's own handler reports `ok`; the chat transcript shows the failure.

### `model.request` / `model.response`

Span: model call; parent is the turn (or the run). Both carry the same `span_id`.

`model.request.data`: `provider` (backend id such as `lmstudio`, `ollama`, `openai`, `anthropic`, `hf`), `model`, `purpose` (`chat`, `compact`, …), `messages` (count), `tools` (count offered), `max_new_tokens`, `temperature`.

With `SOPHON_EVENT_REQUESTS` on, `model.request.data` also has `messages_ref` (list of digests, in order, one per message) and `tools_ref` (list of digests of the tool definitions offered, possibly empty). Both name `request.item` events in the same file.

`model.response.data`: `latency_s`, `finish_reason` (provider stop reason, normalised by the backend), `prompt_tokens`, `completion_tokens`, `cached_tokens` (prompt tokens served from the provider cache; `null` when the provider does not report it), `tool_calls` (count), `tool_call_path` (`structured` when the server returned `tool_calls`, `text` when the calls were read from the reply text, `null` when there were none), `error` (exception type, or `null`), `text` (capped response text; in the browser app, after a stop or an error, the part that was shown).

Token counts are `null` when the backend did not report them.

### `request.item`

Span: single event; parent is the model call (`model.request`) that first sent the item. Written only when `SOPHON_EVENT_REQUESTS` is on, and only once per distinct item in the file. Written before the call that names it.

| `data` field | Meaning |
| --- | --- |
| `hash` | Digest of the redacted item: the first 32 hex characters of the sha256 of its canonical JSON (sorted keys, UTF-8). |
| `body` | The redacted message or tool definition, as sent. |

### `tool.start`

Span: the tool call; parent is the turn. Written before the call executes, so a view can show a call as running. The matching `tool.call` repeats its `span_id`.

| `data` field | Meaning |
| --- | --- |
| `name`, `api` | Tool name and the API label used for display. |
| `arguments` | Full argument object, redacted, as in `tool.call`. |

A call the harness refuses inside the executor (a deny rule, a declined prompt) has a `tool.start` too, followed by a `tool.call` with `status` `refused`. A call a guard stops before it runs has no `tool.start`.

### `tool.call`

Span: the tool call; parent is the turn. Single event for a call that ran; for a guard stop it is the only event of the call (see `tool.guard`).

| `data` field | Meaning |
| --- | --- |
| `name`, `api` | Tool name and the API label used for display. |
| `arguments` | Full argument object, redacted. For `write_file` the `content` is replaced by `content_bytes`, its UTF-8 size. |
| `result` | `{text, truncated, chars}`: redacted result, capped; `chars` is the original length. |
| `status` | `done`: ran and returned a result that does not start with `error:`. `failed`: ran and returned an error, or a call that did not parse. `refused`: a sandbox or policy rule, a declined prompt, or a guard (refusal, repeat, stop request) stopped it before it ran. Added in schema 3. |
| `ok` | `false` when the result starts with `error:`. `true` exactly when `status` is `done`. |
| `latency_s` | Wall time of the tool execution. |
| `permission` | Harness decision for the call (`allow`, `ask`, `deny`, …) as recorded by the gate. |
| `sandbox_mode`, `sandbox_profile` | Sandbox mode and profile name in force. `null` when the harness had not been loaded for the session yet. |

### `approval.request` / `approval.decision`

Span: one approval; parent is the tool call that asked (or the turn). Both carry the same `span_id`. Written for an interactive permission prompt, in the terminal, the Textual app and any client that answers by id. Headless runs answer with no prompt, so they write neither (their refusal is the `tool.call` status). Added in schema 3.

`approval.request.data`: `request_id` (`apr_` plus 12 hex digits, unique per process), `tool`, `summary` (the command or target, redacted), `summary_cut` (`true` when the summary is longer than the log's text limit and its end is missing), `reason` (why the rules asked, for example `shell_exec` or `outside workspace`), `risk` (`in-project-undoable`: a local edit inside the workspace that the editor or memory review can undo; `leaves-sandbox-or-irreversible`: everything else, including every shell command, and anything unknown), `in_project` (`true`, `false`, or `null` when the target is unknown), `undo` (how to undo, empty when it cannot be undone from the app), `network` (`true`, `false`, or `null` when unknown), `sandbox_mode`, `sandbox_profile`, `cwd`, `workspace`, `persist_rules` (the allow rules "always allow" would store), `persist_offered` (`false` for the higher risk level, where that choice is not offered), `timeout_s` (`null` for no timeout).

`approval.decision.data`: `request_id`, `tool`, `decision` (`once`, `persist`, `deny`, or `timeout`), `source` (`ui` when a person answered, `timeout` when the wait ran out). A timeout denies the call.

### `run.end`

Span: single event; parent is the run (headless) or the turn (interactive). One per run: headless runs write it once before `session.end`; an interactive turn that runs the tool loop writes it when the loop ends. Added in schema 3.

| `data` field | Meaning |
| --- | --- |
| `status` | One of the headless `status` words: `completed`, `unverified`, `truncated`, `timeout`, `max-rounds`, `cancelled` (stopped by the user, interactive only), `error`, `overflow`, `malformed-call`. The same value as the headless result's `status`. |
| `rounds`, `tool_calls` | Tool rounds and calls made in the run. |
| `error` | The error text when the run failed, else `null`. |

### `turn.usage`

Span: single event; parent is the turn (or the run, headless). Written when the tool loop ends. Added in schema 3.

| `data` field | Meaning |
| --- | --- |
| `prompt_tokens`, `completion_tokens` | Tokens the backend reported for the last request and the sum over the turn's replies. |
| `rounds`, `elapsed_s` | Tool rounds and wall time of the loop. |
| `spend_usd` | Spend recorded for this turn on an API backend (the energy ledger), or `null` on a local backend, where nothing is recorded. |
| `spend_today_usd` | Spend recorded today so far, or `null` on a local backend. |

### `context.sections`

Span: single event; parent is the turn. Interactive only. Written at turn end, for the next prompt: the same sections as `/tokens` (`system prompt`, `tool schemas`, `rules`, `memory pack`, `skills catalog`, `retrieval`, `editor context`, `conversation`). Added in schema 3.

| `data` field | Meaning |
| --- | --- |
| `method` | `estimate, chars/4`, or `backend tokenizer`, with a note when the tokenizer failed. |
| `window` | The context window used for the share, in tokens. |
| `window_known` | `false` when the size is Sophon's assumption, because neither you nor the server gave one. |
| `total` | Sum of the sections. |
| `sections` | List of `{name, tokens}`, in the order above. |

### `compaction`

Span: single event; parent is the turn, or the run for `/compact now`.

| `data` field | Meaning |
| --- | --- |
| `tokens_before`, `tokens_after` | Estimated conversation tokens (the same estimator as the compact trigger). |
| `dropped_messages`, `dropped_roles` | Count and role histogram of the prefix replaced by the summary. |
| `kept_messages`, `kept_roles` | The verbatim tail that was kept. |
| `summary` | `{text, truncated, chars}` of the new summary, or `null`. |
| `failed` | Reason when compaction did not apply, otherwise `null`. |

Message contents are not logged for dropped or kept messages; they are already in earlier `tool.call` and `model.response` events.

### `context.trim`

Span: single event; parent is the turn. Emitted when the in-turn check elided older tool results to fit the window (see [compact.md](../direction/compact.md)).

| `data` field | Meaning |
| --- | --- |
| `tokens_before`, `tokens_after` | Estimated request tokens before and after the elision. |
| `limit` | Window minus the reply reserve, in tokens. |
| `elided_results` | Count of tool results shortened. |

### `context.overflow`

Span: single event; parent is the turn. Emitted when the in-turn check stopped the turn: trimming and compaction did not fit the request, or one item alone fills the window. No model call follows it.

| `data` field | Meaning |
| --- | --- |
| `tokens_before`, `tokens_after` | Estimated request tokens before any stage, and after all of them. |
| `limit`, `context_length`, `reserve` | Window minus reserve, the model's window, and the reply reserve, in tokens. |
| `largest_item_tokens` | Estimated size of the largest single message. |
| `reason` | Why the turn stopped. |

### `file.write`

Span: single event; parent is the turn. One per `write_file` call that reaches the policy, in task mode only (see [task-mode write_file](../integrations/task-write-file.md)).

| `data` field | Meaning |
| --- | --- |
| `path` | The path as the model wrote it. |
| `bytes` | Bytes written; `0` when refused or failed. |
| `outcome` | `created`, `replaced`, `refused` or `error`. |
| `reason` | `{text, truncated, chars}`: the refusing rule, or the error text, capped. Empty for a write. The content is never logged. |

### `subagent.start` / `subagent.end`

Span: subagent run; parent is the `tool.call` span of the `subagent` or `subagent_fork` call that started it (or the turn, if no tool call is running). Both carry the same `span_id`.

`subagent.start.data`: `run_id`, `provider` (`spawn` or `fork`), `depth` (delegation depth of the child, 1 for a first-level child), `agent_type`, `label` (the call's `description`), `prompt` (`{text, truncated, chars}`), `seed_len` (messages copied from the parent; `0` for `spawn`).

`subagent.end.data`: `stop_reason` (`completed`, `aborted`, `error`, `max-tokens`, `refusal`), `diagnostic` (exception type or message, or `null`), `output` (`{text, truncated, chars}`, the text returned to the parent), `elapsed_s`.

The child's turn is a normal turn span under the subagent span. Its model calls and tool calls are the child's own events, so they are not confused with the parent's. A child failure that is caught and returned to the parent as a tool result shows as `stop_reason: error` here and as `ok: false` on the parent's `tool.call`.

### `tool.guard`

Span: single event; parent is the turn. Emitted each time a tool-loop guard stops or cuts something short. The guard stop also has its own `tool.call`, with `status` `refused` (refusal, repeat, stop request) or `failed` (a call that did not parse).

| `data` field | Meaning |
| --- | --- |
| `kind` | `repeat`: the same call (name and arguments) for the third time in a row, answered with a corrective tool result. `parse_error`: arguments that were not a JSON object, not run; or a text tool call that did not parse (`detail` names the marker and ends `path=malformed-retry`, or says `retries used, the turn ends`). `truncated`: the reply hit the token limit (`finish_reason` `length`, `max_tokens` or `max_new_tokens`), so its tool calls were not run. Written once per continuation (`detail` ends `continuing (n of 2); path=nudge` or `path=generic`) and once more when the turn ends still cut off (`still cut off after 2 continuations`). `round_cap`: `SOPHON_TOOL_MAX_ROUNDS` reached, final answer requested without tools. `cancelled`: Esc (or Ctrl-C) before the call ran. |
| `name` | Tool name, or an empty string for a guard that is not about one call. |
| `detail` | `{text, truncated, chars}`: the parse error, the streak, the finish reason or the round count. |

### `advisor.consult`

Span: single event; parent is the turn. Emitted at each advisor checkpoint the turn reaches, whether or not the advisor was asked. The advisor's own request is a `model.request` / `model.response` pair with `purpose` `advisor`, and its spend row has the same purpose. See [the advisor route](../direction/energy.md#advisor-route-opt-in).

| `data` field | Meaning |
| --- | --- |
| `trigger` | `turn-start`, `failures` (a streak of failed tool calls), `loop-guard` (the repeat guard stopped a call) or `before-done` (a turn that used tools is about to end). |
| `outcome` | `advised`: the advice was sent into the next turn. `skipped`: not asked, because a budget or the energy cap stopped it, or the reply was empty. `error`: the call failed; the turn went on without advice. |
| `provider`, `model` | The advisor route from `SOPHON_ADVISOR_MODEL`. |
| `reason` | `{text, truncated, chars}`: why it was skipped, or the error as `ErrorType: message`. Empty when advised. |
| `advice` | `{text, truncated, chars}`: the advice text when advised. Empty otherwise. |

### `completion.check`

Span: single event; parent is the turn. Emitted in task mode each time the model gives a final answer, when the completion checks are on (see [completion checks](headless-run.md#completion-checks)).

| `data` field | Meaning |
| --- | --- |
| `outcome` | `zero-action`: the run was sent to start the tools. `asked`: the checklist turn was sent. `verified`: accepted after tool calls that followed the last checklist turn. `unverified`: accepted without evidence after the cap; the run ends `unverified`. |
| `checks` | Checklist turns sent so far. |
| `max_checks` | The cap from `--completion-checks`. |
| `actions` | Tool calls made so far in the run. |

### `run.budget`

Span: single event; parent is the turn. Written in task mode (`sophon-cli run`, eval attempts, the Terminal-Bench adapter) when the run's time budget decides a model call: `stop` when a call is refused because the budget cannot fit it, `cut` when a call ran into the budget's own request limit. The run then ends with status `timeout`. See [per-request timeout](headless-run.md#per-request-timeout).

| `data` field | Meaning |
| --- | --- |
| `kind` | `stop`: no call was started. `cut`: the call was cut at the budget's limit. |
| `reason` | Why the budget refused or cut the call. |
| `remaining_s` | Seconds of the run budget left when the call was planned (null when the run has no budget). |
| `timeout_s` | The request timeout the call was given (null for `stop` and for a backend with no request timeout). |
| `min_request_s` | The minimum usable time for a call (`--min-request-s`). |
| `margin_s` | Time kept back for the final write and report (`--budget-margin-s`). |
| `model_calls` | Model calls made so far in the run. |

### `hook.run`

Span: single event; not nested in a span. Written once for each hook that runs, whatever its event, whether or not it blocked (see [hooks](../hooks.md)).

| `data` field | Meaning |
| --- | --- |
| `event` | Hook event: `SessionStart`, `UserPromptSubmit`, `PreToolUse`, `PostToolUse` or `Stop`. |
| `tool` | Tool name the event is about, or empty for events that have no tool. |
| `hook` | Where the hook is configured: the file and the event entry, for example `/home/me/.sophon/hooks.yaml: PreToolUse[0]`. |
| `source` | `user`, `project` or `cli`. |
| `argv0` | First word of the hook's command. The rest of the argv is not logged. |
| `exit_code` | The exit code, or `null` when the hook timed out or did not start. |
| `decision` | `allow`, `deny`, `ask`, `block`, or empty when the hook had no opinion. |
| `blocks` | `true` when this run stopped the tool call (a deny, or a failure with `on_failure: block`). |
| `reason` | The reason the hook gave, redacted and capped. |
| `failure` | Why the run counts as a failure (timeout, could not start, bad exit code, bad JSON), or empty. |
| `on_failure` | The hook's failure mode: `allow` or `block`. |
| `timed_out`, `duration_s` | Whether the timeout fired, and the wall time. |
| `stderr` | The hook's stderr, redacted and capped at 2,000 characters. |

### `hook.config`

Span: single event. Written when a hooks file has a problem: it cannot be read, is not valid YAML, or has an entry that was skipped. The other hooks still load. With no event log open, the same problem goes to stderr.

| `data` field | Meaning |
| --- | --- |
| `problem` | One line that names the file and the entry. |

## Schema history

- **2**: a subagent run's events hang under its own `subagent` span, not the parent's turn. The `tool.call` span id is the parent of that subagent span. Added `subagent.start` and `subagent.end`. Readers that assumed every model or tool event sits directly under a turn must follow `parent_span_id` through the subagent span.
- **1**: first release of the log.

## Redaction

- A key whose name contains `api_key`, `password`, `secret`, `authorization`, `cookie`, `credential`, `private_key`, or ends in `token` is replaced with `[redacted]`. Counts such as `prompt_tokens` and `max_tokens` are kept.
- Strings are passed through `cli.key_prompt.redact_secrets`, and `Bearer <credential>` is masked.
- Redaction runs on every string in `data`, including tool arguments and results.

## Size caps

Each string in `data` is capped at 16,000 characters. A cut value ends with `[truncated: N chars omitted]`. Results carry an explicit `truncated` flag.

## Crash behaviour

- Each event is one `write` followed by a `flush`. The file is never rewritten.
- A hard kill can leave a partial last line. `read_events()` in `cli/host/event_log.py` drops a torn final line and raises on a bad line anywhere else.
- A write error (for example a full disk) prints `(event log disabled: …)` to stderr and stops logging for the process. The chat continues.

## Rebuilding a request

With request capture on, `cli.host.replay` rebuilds the messages and tool definitions of one model call. List the captured calls, then print one:

```sh
PYTHONPATH=src uv run python -m cli.host.replay events-<session_id>.jsonl
PYTHONPATH=src uv run python -m cli.host.replay events-<session_id>.jsonl <span_id>
```

The first form prints one line per captured call: span id, purpose, and message count. The second prints a JSON object with `provider`, `model`, `messages`, and `tools`. The messages list is in the order sent, so it can be fed to another chat-completions client or converted to a trajectory format.

From Python:

```python
from pathlib import Path
from cli.host.event_log import read_events
from cli.host.replay import captured_calls, rebuild_request

events = read_events(Path("events-….jsonl"))
first = captured_calls(events)[0]["span_id"]
request = rebuild_request(events, first)  # request.messages, request.tools
```

`rebuild_request` raises `ValueError` for a call that was not captured, and for a log whose items are missing (a truncated file). It never returns a partial request.

## Reading the log

```python
from pathlib import Path
from cli.host.event_log import read_events

events = read_events(Path("events-….jsonl"))
children = [e for e in events if e["parent_span_id"] == turn_span_id]
```

## Not covered yet

- No trajectory exporter (Harbor or Terminal-Bench format). `cli.host.replay` rebuilds each captured request, but does not convert a whole session.
- Tool results inside the request are capped at 16,000 characters each, so a replayed call can differ from the one sent when a result was longer.
- No `fsync` per event: a power loss can drop the last few lines the OS had not yet written. A process crash does not.

### `chat.note`

Span: single event; parent is the turn or the run. Written only by `sophon-cli serve`, for a plain status line the terminal would print to stderr (for example "No model weights are loaded"). The browser shows these lines as notices.

| `data` field | Meaning |
| --- | --- |
| `text` | The line, redacted and capped like other text. |

### `message.user`

Span: single event; parent is the run. Written only by `sophon-cli serve`, once per message the browser sends, before the turn starts. It is how a browser view knows what the user asked, since `turn.start` carries no text.

| `data` field | Meaning |
| --- | --- |
| `text` | The message, redacted and capped like other text. |
| `files` | The name, size and kind of each attached file. Left out when there is none. |
| `written` | `true` when Sophon wrote the message for the user, such as a review. Left out otherwise. |

### `chat.rewind`

Span: single event; parent is the run. Written only by `sophon-cli serve`, when the user sends the last message again or a new text for it. The message and all that followed are no longer part of the chat; the next `message.user` takes their place.

| `data` field | Meaning |
| --- | --- |
| `to` | The number of the message's record in the chat, as the browser sees it. A log file counts for itself, so it can differ from the `seq` there. |
