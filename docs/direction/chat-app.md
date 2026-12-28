# Chat app: engine seam, events and phased plan

Status: design, slice 1 in progress. Read [VISION.md](../VISION.md) first. The terminal stays the product: every task the app can do must also be doable from `sophon-cli chat` or `sophon-cli run`. The chat app is a second view over the same engine, not a second engine.

## Decisions

1. **One engine, several views.** The Textual app, the inline terminal view (phase 2), and a browser or native window (phases 3 to 5) render the same events. No view holds state the event stream does not carry.
2. **Two layouts for the chat-only app.** A three-pane workspace (sessions list, chat, inspector) and a terminal mode: an inline view that does not take over the screen. The workspace is phase 4; the terminal mode is phase 2.
3. **The shared state vocabulary.** These names are the contract between the engine and every view. A view may draw them differently. It may not invent other states for the same facts.
4. **Approvals are engine state.** A permission request has an id. The engine decides, from its own records, whether an answer matches a pending request. A client sends an id and a decision and nothing else.
5. **Headless and interactive share one vocabulary.** A run ends with one status, the same words as `RunReport.status` in headless runs.
6. **Schema changes are additive where possible.** This slice adds event types and fields and bumps the schema to 3 (see [event log reference](../reference/event-log.md)). Existing consumers keep working when they ignore unknown types.

## State vocabulary

### Tool call

| State | Source event | Meaning |
| --- | --- | --- |
| queued | `model.response` with `tool_calls` (no `tool.start` yet) | the model asked for the call; it has not run |
| running | `tool.start` | the call is executing; elapsed time is `ts` now minus `ts` of the start |
| done | `tool.call` with `status: "done"` | the call returned a result that does not start with `error:` |
| failed | `tool.call` with `status: "failed"` | the call ran and returned an error (exit code, exception text, bad input) |
| refused | `tool.call` with `status: "refused"` | a sandbox or policy rule stopped the call before it ran: a deny rule, a sandbox profile that does not allow the tool, a user decline, or the repeated-refusal guard |

`refused` is kept apart from `failed` so a view can say why nothing ran. The refusal line is the one from #101 (`refused_message()` in `integrations/shell/refusal.py`), which says the call was refused and will not be run again.

A call that a guard stops before it runs (the refusal guard, the repeat guard, a stop request, or a call that did not parse) is still reported with one `tool.call`, so every call has exactly one terminal state. Guard stops have no `tool.start`. Their status is `refused` for the refusal guard, the repeat guard and a stop request, and `failed` for a call that did not parse.

The harness check runs inside the executor. A call the harness refuses (a deny rule, a sandbox profile that does not allow the tool, a declined prompt) therefore has a `tool.start` first, then a `tool.call` with `status: "refused"`. A view that shows "running" briefly for such a call is correct: the engine only knows it was refused once the check ran.

### Approval

An approval is a request the engine raises when `Harness.authorize` returns `ask`.

Request fields (`approval.request`):

| Field | Meaning |
| --- | --- |
| `request_id` | unique per process, `apr_` plus 12 hex digits |
| `tool`, `summary` | the tool and its command or target, redacted |
| `reason` | why the rules asked (`shell_exec`, `outside workspace`, `ask rule`, ...) |
| `risk` | `in-project-undoable` or `leaves-sandbox-or-irreversible` |
| `in_project` | `true` only when every target is inside the workspace; `null` when unknown |
| `undo` | how to undo, when it is undoable (for example "reject in the editor review tab"); empty otherwise |
| `network` | `true` or `false`; `null` when unknown |
| `sandbox_mode`, `sandbox_profile` | from the harness |
| `persist_rules`, `persist_offered` | the allow rules that "always allow" would store, and whether that choice is offered |

Risk rules. The default is the higher level. A request is `in-project-undoable` only when all of these hold: the tool is one of the edit tools (`editor_propose_edit`, `memory_propose`) with its target inside the workspace; the call needs no network; and no shell runs. Everything else, including every `shell_exec`, every `github_create`, every VM tool, and every unknown tool, is `leaves-sandbox-or-irreversible`. For that level `persist_offered` is `false`: the "always allow" choice is not offered, and a remote client that sends `persist` for it is refused.

Decision (`approval.decision`): `once`, `persist`, `deny`, or `timeout`. `timeout` is recorded as a `deny` for the tool result. The decision is also reported with its `source`: `ui` (a person answered), `timeout`, or `rule` (reserved for a later slice).

### Run end

`run.end` carries one `status`, the same words as headless `RunReport.status`:

`completed`, `unverified`, `truncated`, `timeout`, `max-rounds`, `cancelled` (stopped by the user), `error`, `overflow`, `malformed-call`.

`cancelled` is new to the vocabulary for interactive runs. Headless runs have no cancel, so their status never uses it. `timeout` is only produced by headless runs.

### Per turn

| Event | Content |
| --- | --- |
| `context.sections` | tokens per section of the next prompt, the `/tokens` sections (`SECTION_NAMES`), with the counting method |
| `turn.usage` | prompt and completion tokens, model rounds, elapsed seconds, spend in USD for this turn and today's total when an API regime records spend; `spend_usd` is `null` on local backends |

### Checks before done

The completion check (`completion.check`) already exists. It runs only when a gate is configured, which today is the headless `--completion-checks` path. The interactive path passes no gate, so no `completion.check` event appears there. Adding a gate to the interactive path is a later slice; the vocabulary is fixed now so the views do not change when it arrives.

## Event additions (slice 1)

| Type | When | Span |
| --- | --- | --- |
| `tool.start` | before a tool executes | span id `S`; the matching `tool.call` repeats `S` |
| `tool.call` | after the call | `S` (as before); new field `status` |
| `approval.request` | `authorize` returned `ask` and the engine is about to wait | own span, parent = tool span |
| `approval.decision` | the request was answered or timed out | same span as its request |
| `run.end` | the tool loop ended (interactive) or the headless run finished | run span |
| `context.sections` | turn end, interactive only | parent = turn |
| `turn.usage` | turn end, interactive and headless | parent = turn |

`tool.call.status` is one of `done`, `failed`, `refused`. `ok` stays for old readers: `ok` is `true` only for `done`.

## Per-session IO

The UI seam is `ChatIo` (`cli/chat.py`). Today it is one process-global object (`_CURRENT_IO`). Slice 1 moves it to `cli/session_io.py`:

- `ChatIo` belongs to the session state. A new session takes the io that `configure_chat_io()` last set, so existing callers keep working.
- While a turn runs, the io of its session is bound in a `contextvars` variable. The module-level helpers (`_emit`, `_ask_permission`, `prompt_choice`) read that binding and fall back to the process default when nothing is bound.
- `configure_chat_io()` and `reset_chat_io()` stay as the compatibility shim for the Textual app and the REPL. Their behaviour does not change.

Two front ends in one process then no longer collide, because each turn reads its own io.

## Approval registry and timeout

`cli/session_io.py` holds an `ApprovalRegistry` per session:

- `open(request)` returns a pending entry with an id and a `Future`.
- `answer(id, decision)` resolves a pending entry. It returns `False` for an unknown, expired, or already-answered id, and the engine treats that as deny. A rejected answer changes nothing.
- `wait(pending)` blocks for the decision. With a timeout set, it returns `deny` (decision `timeout`) when the time runs out, and the entry is closed so a late answer is refused. `unanswered` is then set: until the next turn starts, `_ask_permission` denies without asking.

Timeout: `SOPHON_APPROVAL_TIMEOUT_S` sets it, and a `ChatIo` can override it. Unset means no timeout, so the terminal and the Textual app behave as today. A client that is not a person at the terminal (the browser server in phase 3) must set a timeout; the server refuses to start without one.

The Textual prompt and the terminal prompt keep the blocking `on_permission` callback. The engine resolves the registry entry from that callback's answer, so their behaviour is unchanged, and the one-shot and id rules still hold for them. Only the `on_approval` path (phase 3) accepts answers by id from outside.

## Security rules for the local server (phase 3)

These apply to `sophon-cli serve`. They come from the UI inventory, section 5, and are fixed here before any server code exists.

- **Bind** `127.0.0.1` only. Never `0.0.0.0` or `::`. Port `0` (ephemeral), printed as the URL.
- **Token**: `secrets.token_urlsafe(32)` per process, required on every request, including the event stream and static files. The token travels in the URL fragment and then in a header. No query string (logs and history keep it). A cookie only if needed, with `HttpOnly; SameSite=Strict`.
- **Host and Origin**: reject any `Host` other than `127.0.0.1:<port>` or `localhost:<port>` (DNS rebinding). Every POST needs a matching `Origin`, a custom header, and `Content-Type: application/json`. No CORS headers.
- **Approvals**: the client sends `request_id` and a decision. The engine decides whether the id is pending, whether the decision is offered, and whether it is persisted. The client never sends rule text, a sandbox profile, or a permission mode. Mode changes go through the same command path as `/mode` and need a human answer.
- **Output is untrusted.** Model and tool text is shown as text or sanitized markdown. No `innerHTML` with model content. Strict CSP: `default-src 'self'`, no inline script.
- **Secrets**: events are redacted at emit (`redact_value`). Heartbeat text shown in a view must pass the same redaction; this is checked before the server ships, not assumed.
- **Static files**: served only from an allow-list of package-data paths. No path join from request input.
- **Input**: request bodies are capped. Malformed JSON gets 400, never an unhandled exception.
- **Single user.** No multi-user or remote access. The docs say so.

## Phased plan

1. **Slice 1 (this change): engine seam and events, no UI.** Design doc; per-session `ChatIo`; approval registry with ids, timeout and risk fields; the events above; schema 3; tests with scripted backends. The Textual look does not change, and no server is added.
2. **Inline terminal renderer.** A renderer for the same events in the terminal mode (Rich live region, UTF-8, about 80x24). It implements the states above with plain text and no graphics. `prompt_toolkit` would be a new dependency and needs a blueprint; a plain input line comes first.
3. **`sophon-cli serve` on 127.0.0.1, opened in the browser.** Token, static page, the event stream over SSE from the event log mirror, and approvals by id through `on_approval`. The page opens in the user's browser with `webbrowser.open`. Needs `package-data` for the static files and a page in `docs/`.
4. **Workspace UI with the terminal-mode switch.** Sessions list, chat and inspector panes in the browser page, built on the phase 3 stream, with a switch to the phase 2 terminal mode. The visual design (blue, metallic, black) is decided in this phase.
5. **Native window: now the main shell.** Owner decision (later than the plan above): the native window is the way to use the app, and the browser is not the goal. `sophon-cli app` opens the phase 4 page in a window on pywebview, with the serve layer started inside the process on a private port and token. `sophon-cli serve` stays as the transport and for development. The window's dependency and its per-OS notes are in [reference/app.md](../reference/app.md). Packaging as an installable app is a separate phase, described there.

## Measuring agent effects

Slice 1 changes no agent decision. Approval timing is the one behaviour that can change, and only for the timeout case, which is off by default. Once a local model is available, `/eval agent` should show the same pass rate and the same stop reasons before and after the change. Until then, the scripted-backend tests in `tests/` are the check.

## Not in slice 1

- No server, no browser page, no inline renderer.
- No change to the Textual UI's look or keys.
- No completion gate in the interactive path.
- No headless approval events: headless runs have no one to ask, so nothing is raised.
