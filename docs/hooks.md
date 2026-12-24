# Hooks

Hooks are commands you configure to run at fixed points of the agent loop. A hook can stop a tool
call before it runs and tell the model why. The vocabulary follows Claude Code and Codex, so a hook
script written for either can run here without edits. The design is in
[direction/hooks.md](direction/hooks.md).

Status: phase 1. Five events are implemented, in chat and in `sophon-cli run`: `SessionStart`,
`UserPromptSubmit`, `PreToolUse`, `PostToolUse` and `Stop`. Subagent runs carry the parent's hooks, and
`sophon-cli eval-agent --hooks FILE` runs one hooks file in each attempt (see Limits).

| Event | When | What a hook can do |
| --- | --- | --- |
| `SessionStart` | Once, when the session (or the run) starts | Add context. It goes on the first prompt. |
| `UserPromptSubmit` | Before each prompt is answered | Refuse the prompt (`decision: "block"`; the reason is shown and the prompt is dropped), or add context to it. In a headless run a refused prompt ends the run as an error. |
| `PreToolUse` | Before each tool call, after the sandbox check | Deny the call with a reason, or allow it past the prompt. |
| `PostToolUse` | After each tool call ran | Add context after the result. It cannot change the result text or stop the call, which already ran. A block here becomes context saying so. |
| `Stop` | When the model would end the turn with no tool call | Keep the turn going: `decision: "block"` with a `reason` adds the reason as a user message and runs the model again. Each continuation spends a round of `max-rounds`, so a hook that never relents ends the turn at the budget. `stop_hook_active` is `true` on the runs after the first continuation. |

## Where hooks come from

| File | Read when | Notes |
| --- | --- | --- |
| `~/.sophon/hooks.yaml` | Always | Your own hooks, outside any repo. |
| `<repo>/.sophon/hooks.yaml` | Only when the repo is trusted, and each hook once you approve it | `<repo>` is the repo of the folder you launched the chat in (its git root), or of `--workdir` for `sophon-cli run`. Same trust as that repo's `AGENTS.md` and project skills: `/rules trust` in chat. Then each hook still needs your approval (see Approval). The model cannot write this file (see Limits). |
| `--hooks FILE` on `sophon-cli run` | When given | Repeat the flag for more files. |

Hooks from the three sources run in that order. Within a file, they run in the order written.

## Approval

A project hook runs only after you approve it. Trusting the repo (`/rules trust`) lets its file
load; approval then goes hook by hook. Each hook is identified by a content hash of what it does:
its event, its command, its matcher, its timeout and its `on_failure`. Reordering the file keeps the
approvals. Changing any of those gives the hook a new hash, so that hook is skipped until you
approve again, and its unchanged neighbours keep running.

```text
/hooks                      status: trust, each project hook, the diff since the last approval
/hooks approve              accept the repo's current hook file
sophon-cli hooks status     the same, in a terminal (--repo PATH)
sophon-cli hooks approve    asks first; --yes for scripts
```

The record is `~/.sophon/hook-approvals.json`, keyed by repo, with the hashes and the file text you
approved. It is outside any repo, so a repo cannot approve itself, and the model cannot write it:
the editor and memory tools refuse it, and a shell command in `full` has it put back (see Limits).
If the record cannot be read, nothing is approved and approving does not overwrite it.

An approval takes effect from the next session, like any change to a hook file.

Which folder is approved: `/hooks` covers the repo the chat loads hooks from, the one you launched it
in. `sophon-cli hooks --repo PATH` covers `PATH`, so pass the `--workdir` that a `sophon-cli run` uses.

User hooks (`~/.sophon/hooks.yaml`) are not approved hook by hook. They are your own file, outside
any repo, and no repo can change them. The threat approval answers is a repo's hook file changing
under a repo you trusted, for example after a `git pull`. `--hooks FILE` on `sophon-cli run` is
the command line, which you typed.

Hook files are read when a session starts (chat start, or the start of a `sophon-cli run`). A change
to a file applies from the next session; a running session keeps the hooks it started with.

## Config format

```yaml
hooks:
  PreToolUse:
    - matcher: shell_exec          # optional: a regex matched against the whole tool name
      command: [python3, /home/me/bin/no_rm.py]   # argv list. No shell is involved.
      timeout: 10                  # seconds, 1 to 600. Default 600.
      on_failure: block            # allow (default) or block: what a failed run means
    - matcher: [editor_propose_edit, memory_propose]   # or a list of exact names
      command: [python3, /home/me/bin/paths.py]
```

Without `matcher`, the hook runs for every tool call. Events other than `PreToolUse` and
`PostToolUse` have no tool, so a `matcher` on them is ignored.

A bad entry is skipped and reported in the event log as a `hook.config` event (see
[event log](reference/event-log.md)). The rest of the file still loads.

## The contract

The hook reads one JSON object on stdin. For `PreToolUse` it looks like this:

```json
{"session_id": "...", "cwd": "/path/to/repo", "hook_event_name": "PreToolUse",
 "tool_name": "shell_exec", "tool_input": {"command": "rm -rf build"}}
```

The hook answers with its exit code and, optionally, JSON on stdout:

| Exit code | Meaning |
| --- | --- |
| `0`, no output | No opinion. The call goes on to the normal rules. |
| `0`, JSON object | The object is applied (below). |
| `2` | Blocks. Stderr is the reason the model sees. |
| anything else, a timeout, or a start error | A failure. `on_failure` decides: `allow` lets the call go on, `block` stops it. Either way the run is logged. |

JSON on stdout (exit 0). Top level or inside `hookSpecificOutput` both work:

- `permissionDecision`: `deny` stops the call and `reason` is shown to the model. `allow` skips the
  "ask" prompt. `ask` changes nothing in this version.
- `decision: "block"` with `reason`: the same as `deny` for `PreToolUse`.
- `additionalContext`: text for the model, where the event allows it (see the table above).

Malformed JSON, or a value that is not one of these, is a failure.

### What `allow` can and cannot do

A hook's `allow` only skips the permission prompt. It never overrides:

- a `deny` rule in `.sophon/harness.yaml`,
- plan or chat mode,
- the sandbox profile check (it runs before the hook),
- the circuit breaker (for example `rm -rf /`), which still asks.

If several hooks match, the first `deny` or block stops the run and later hooks do not run.

## Sandbox

A hook runs inside the sandbox profile the session is in:

- `full`: the hook runs as you, with the full environment.
- `read-only` and `workspace-write`: the hook is wrapped by the same Landlock, bubblewrap or
  Seatbelt builders that wrap shell commands, and the same secret-stripped environment is used.
- `vm`: the host has no VM for hooks, so the hook runs confined as `read-only` on the host.
- Windows: a confined hook fails with a reason, so it is never run unconfined.

Hooks get no scratch directory inside the sandbox in this version.

## Timeouts and failures

A hook that runs past its `timeout` is killed with its process group, and the run counts as a
failure. Stdout and stderr are each kept to 64 KiB; the rest is dropped.

Use `on_failure: block` for a hook that guards something. A guard that fails open is no guard.

## Logging

Every run writes a `hook.run` event to the session event log: the decision, the reason, the exit
code, the failure, the duration, and the first word of the command. The full argv is not logged.
Stdout is not logged; stderr is logged, redacted and capped. Without an event log, a blocked or
failed run is printed to stderr.

## Headless runs

`sophon-cli run` (see [headless run](reference/headless-run.md)) reads:

- your user hooks,
- the files given with `--hooks`,
- the repo's `.sophon/hooks.yaml`, only when the repo is trusted.

A headless run has no human to ask, so a call that would prompt is denied unless a `PreToolUse`
hook allows it. Use that for a CI policy that allows a class of calls:

```sh
uv run sophon-cli run --model qwen2.5-coder-7b --allow shell_exec \
  --hooks ci/hooks.yaml --prompt "Fix the failing test in tests/test_pagination.py"
```

## Measuring a hook

Hooks change agent behaviour, so measure them with `/eval agent` the same way as other harness
changes: run the smoke set with and without the hook file, on the same model and attempts, and
compare pass rate, rounds and tool calls. A blocked call shows up as a `tool.call` with
`permission: deny` and a `hook.run` event with `blocks: true`. A blocked call the task still
passes is a finding about the hook.

## Limits

- Subagent runs run the parent's hooks: the `PreToolUse` gate, and `PostToolUse` and `Stop` for the
  child's turns. `SessionStart` and `UserPromptSubmit` do not run for a child.
- `/eval agent` in the chat runs no hooks. `sophon-cli eval-agent --hooks FILE` runs the one file it
  names in every attempt, and not the user's or the repo's hooks (see the agent eval reference).
- The model's editor and memory tools refuse to write the hook files, `harness.yaml`,
  `harness.local.yaml`, `mcp.yaml`, `injected.yaml` and the user's `~/.sophon/hooks.yaml`.
  A model's shell command cannot change them either. In the `read-only` and `workspace-write`
  profiles the OS keeps `.sophon` read-only. In `full`, which runs unconfined, the guard reads these
  files before each such command and puts back any it changed, after the command exits. A process
  the command leaves running can still write them later. The human's own `!` shell is not guarded.
  A shell write to a hook file is therefore reverted, not run, as long as the command ends first.
- A hook's stdout is read whole by the runner before it is capped, so a hook that writes very large
  output uses memory until it exits.

## Not in this version

- `PostToolUse` replacing the result text. It adds context only.
- Handler types other than `command` (`http`, `prompt`, `agent`).
- Hooks that rewrite tool arguments.
