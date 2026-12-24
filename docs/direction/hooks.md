# Hooks: design

Status: phase 1 is implemented for five events: `SessionStart`, `UserPromptSubmit`, `PreToolUse`,
`PostToolUse` and `Stop`. Subagent runs run the parent's hooks. Eval attempts run the one hooks file a
suite names (`sophon-cli eval-agent --hooks`). The user guide is
[hooks.md](../hooks.md). The principle is HOOK-1 in the vault's Harness Engineering catalog:
adopt the hook vocabulary that Claude Code and Codex share, so that an existing hook script ports to
Sophon without edits. This note maps each shared event to a
point in Sophon's loop and fixes the rules that stop hooks from weakening the permission gate.

Sources: [Claude Code hooks](https://code.claude.com/docs/en/hooks) and
[Codex hooks](https://learn.chatgpt.com/docs/hooks.md). Both documents agree on the event names,
the exit-code rule (2 blocks), `decision: "block"` on `Stop`, and the 600 s default timeout.

## Scope

- In: the event names, the handler contract, where each event fires, what each may do, and the
  safety rules.
- Out: code, config keys, new event-log types, and the in-process plugin route (Pi and opencode
  style). HOOK-6 argues that plugins are a different decision with a larger trust cost. They are not
  covered here.

## Event mapping

Sophon points are named by function. "Gate" means `harness.gate.Harness.authorize`.

| Event (Claude Code, Codex) | Sophon loop point | Can block | Can add context | Notes |
| --- | --- | --- | --- | --- |
| `SessionStart` | `cli/chat_events.py` `attach_chat_events` (chat), `cli/headless_run.py` `run_headless` (headless) | no | yes | Fires once per session or run, after the event log opens. |
| `UserPromptSubmit` | `cli/tui/app.py` `_submit_prompt_line` reaches `cli/chat.py` `run_chat_generation` (the turn span) for non-command lines | yes | yes | Slash commands go through `dispatch_chat_line` and are not prompts; they do not fire it. |
| `PreToolUse` | `harness/gate.py` `Harness.authorize`, called from `cli/chat.py` `_authorize_tool` and `eval/agent/tools.py` `ToolExecutor` | yes (deny) | yes | Runs after the sandbox check and before the rule evaluation. See the ordering rule below. |
| `PermissionRequest` | The `ask` branch of `Harness.authorize`. The chat answers through `cli/chat.py` `_ask_permission`; headless has `ask=None` and denies | yes (deny) and allow | no | In headless runs this is the only way to answer "ask" without a human. |
| `PostToolUse` | `cli/agent_runtime.py` `run_tool_loop`, after `execute_tool` and before the result is appended | no (the call ran) | yes, and may replace the result text | Replacing text keeps the event log honest only if the replaced text is what the event records. |
| `PostToolUseFailure` | Same point, when the result starts with `error:` (`ToolCallTrace.ok` is false) | no | yes | Split out of `PostToolUse` as in both references. |
| `Stop` | `cli/agent_runtime.py` `run_tool_loop`, at the `break` taken when the reply has no tool calls | yes: `decision: "block"` | yes | A block adds the reason as a new user message and runs the loop again (HOOK-4). |
| `SubagentStart`, `SubagentStop` | `harness/subagent/driver.py` `run_in_process` | start: yes; stop: as `Stop` | yes | Subagent runs write no events today (see the event-log reference). |
| `PreCompact`, `PostCompact` | `cli/chat.py` `_run_compact` (`/compact`), and in-turn compaction in `cli/turn_compact.py` `_summarize_prefix` and `_fold_session` | yes (pre) | no | A hook cannot change which messages are dropped, only veto the compaction. |
| `SessionEnd` | `cli/chat_events.py` `end_chat_events`, `cli/headless_run.py` after the loop | no | no | Short timeout; its output is only logged. |

Events not mapped in the first version: `PermissionDenied`, `StopFailure`, `Notification`,
`Elicitation`, `ConfigChange`, `CwdChanged`, `FileChanged`, `InstructionsLoaded`, the worktree and
model-switch events, and the task events. Each has no Sophon loop point yet. Add one when its loop
point exists, not before.

## Handler contract

Adopt the shared contract, with the command handler as the only handler type at first:

- **Command.** The handler is an argv list, run without a shell (HOOK-1; the repo rule on
  `subprocess` requires it). Input is the event payload as JSON on stdin.
- **Exit codes.** `0`: success, and any JSON on stdout is applied. `2`: blocking error; stderr is
  the reason sent back to the model. Any other code is non-blocking: it is logged and the action
  goes on.
- **JSON decisions.** `permissionDecision` (`allow`, `deny`, `ask`) with a reason on `PreToolUse`
  and `PermissionRequest`; `decision: "block"` with `reason` on `Stop` and `UserPromptSubmit`;
  `additionalContext` on the events that allow context.
- **Matchers.** On tool events: an exact tool name, a list of names, or a regular expression. The
  per-handler `if` condition that Claude Code uses is left out of the first version.
- **Timeout.** 600 s by default, as in both references. A hook may set a shorter one.
- **Failure mode.** Each hook says what a timeout or a crash does: `onFailure: allow` or
  `onFailure: block`. HOOK-3 says make this explicit. The default is `allow`, as in both references,
  and it is logged. A security check needs `onFailure: block` and should not rely on the default.

## Rules that keep the gate in charge

These follow from HOOK-2 and HOOK-3. They are part of the design, not optional.

1. **Hooks tighten, the gate decides.** A `PreToolUse` `deny` stops the call. A `PreToolUse` `allow`
   only skips the "ask" prompt. It never overrides a `deny` rule, the sandbox profile, the circuit
   breaker, or a plan-mode refusal.
2. **Ordering.** A tool call runs in this order: sandbox resolution and profile check, then
   `PreToolUse` hooks, then the rule evaluation (`deny`, `ask`, `allow`), then `PermissionRequest`
   hooks (only for a call that would ask), then the human prompt if there is one, then execution,
   then `PostToolUse`. A hook that rewrites arguments must run before the rule evaluation, so that
   the gate sees the arguments that will run. Rewriting is not in the first version.
3. **Headless runs.** `sophon-cli run` and the eval have no human. A call that would ask is denied
   unless a `PermissionRequest` hook answers. This is the intended way for a CI policy to allow a
   class of calls without a prompt. The hook's answer is logged with the decision.
4. **Trust.** A hook that comes from the project (not the user's own config) is skipped until it is
   reviewed, and the approval is tied to a hash of the hook's command and file (HOOK-5). A changed
   hook is skipped until it is approved again. Managed hooks, if they exist, can be the only ones
   allowed.
5. **Stop continuation is bounded.** A `Stop` block adds a message and runs the loop again. It must
   count against the round budget (`tool_max_rounds`), and the event log must show each block, or a
   hook can keep a turn running forever.
6. **Context is explicit.** Hooks run outside the model's context. They add to it only through
   `additionalContext` (HOOK-8).
7. **Coverage is said, not assumed.** Hooks see the tool calls that pass through
   `Harness.authorize` and `run_tool_loop`. Any path that bypasses them is listed in the docs.
   Subagent calls run through `run_tool_loop` on a child state copied from the parent, and the
   child's gate carries the parent's hook engine (see [subagents.md](subagents.md)).

## Logging

A hook run should be visible in the session event log. The plan is one new event type, `hook.run`,
with the event name, the matcher, the handler's exit code, the decision, the duration, and whether
the timeout or the failure mode applied. Adding a type keeps schema version 1 (see the
[event-log reference](../reference/event-log.md)). Hook stdout and stderr are redacted with the
same rules as the other events.

## Measuring a change

Hooks change agent behaviour, so they go through `/eval agent`, as any harness change does:

- Run the smoke set with and without a hook set, the same model and the same attempts. Compare the
  pass rate, rounds and tool calls.
- A blocking `PreToolUse` or `Stop` hook should show up as a `tool.guard` or `hook.run` event. An
  eval run where the hook blocked and the task still passed is a finding about the hook, not the
  model.
- A `Stop` hook that makes the agent loop should raise rounds without raising the pass rate. That
  is the signal to look for.

## Open questions

1. **Where hook config lives.** `.sophon/harness.yaml` is a sensitive path (AGENTS.md), so putting
   hooks there would make every hook change a flagged change. A separate `.sophon/hooks.yaml` is
   cleaner but is a new file and needs its own blueprint entry.
2. **Handler types.** Claude Code also has `http`, `prompt` and `agent` handlers. Codex parses
   `prompt` and `agent` and skips them. The first version has `command` only.
3. **Hook trust before the first hook ships.** HOOK-5 is a rule here. Whether it is enforced
   before the first project hook can run is a decision for the blueprint.
4. **Hooks in headless runs.** Whether `sophon-cli run` reads the project's hook config, or only
   hooks given on the command line, mirrors the question about `.sophon/harness.yaml` in
   the `sophon-cli run` permissions section (PR #54). The first version should take only
   the command line, so a run does not inherit a developer's local hooks.

### Decisions for phase 1

These were decided for the first implementation. Each is a default that is easy to change.

1. **Config file.** Hooks live in `~/.sophon/hooks.yaml` (always read) and `<repo>/.sophon/hooks.yaml`
   (read only for a trusted repo). `.sophon/harness.yaml` is not used: it is a sensitive path, and a
   hook change should not be a permission change. The model cannot edit either file through the
   editor or memory tools.
2. **Handler types.** `command` only, as above.
3. **Trust.** The repo's hooks follow the `AGENTS.md` trust (`/rules trust`), per repo, and each
   project hook also needs approval by content hash (HOOK-5, rule 4 above): `/hooks approve` or
   `sophon-cli hooks approve`, recorded in `~/.sophon/hook-approvals.json`. A changed hook is skipped
   until approved again. User hooks are not approved hook by hook; see [hooks.md](../hooks.md#approval).
4. **Headless runs.** `sophon-cli run` reads the user's hooks and the `--hooks FILE` arguments
   always, and the repo's hooks only when the repo is trusted. This differs from the first
   suggestion in question 4: a run does take a developer's user-level hooks, because the user asked
   for them.
5. **Sandbox.** A hook runs in the session's sandbox profile: as the user for `full`, and wrapped by
   the shell's Landlock, bubblewrap or Seatbelt builders otherwise. A `vm` session runs its hooks
   read-only on the host. Windows refuses to run a confined hook.
6. **Ask.** A `PreToolUse` `ask` changes nothing. A `PreToolUse` `allow` skips the prompt but not a
   deny rule, plan mode or the circuit breaker, as rule 1 above says.

## Related

- `sophon-cli run` (`src/cli/headless_run.py`, PR #54): the run command these events attach to.
- [harness.md](harness.md): tools, permissions and the agent loop.
- [compact.md](compact.md): the compaction points that `PreCompact` and `PostCompact` would use.
- [event-log.md](../reference/event-log.md): the event schema a `hook.run` type would extend.
