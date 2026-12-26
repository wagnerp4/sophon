# Task-mode `write_file`

`write_file` is a task-mode tool that writes a whole file. It is for the headless paths only: eval
attempts (`/eval agent`, `sophon-cli eval-agent`), `sophon-cli run`, and the Terminal-Bench
adapter. The chat never offers it. Chat edits keep their propose and accept flow through the
editor.

It is off unless you turn it on. Its purpose is to remove the shell quoting that broke multi-line
writes in the nemotron baseline: `echo` and `printf` left a literal `\n`, and `sed -i` was refused
when it needed a temporary file at the root.

## Turn it on

| Where | Switch | Default |
| --- | --- | --- |
| Environment | `SOPHON_TASK_WRITE_TOOLS=1` (also `on`, `true`, `yes`) | off |
| `/eval agent` | `--write-tool on\|off` | environment default |
| `sophon-cli eval-agent` | `--write-tool on\|off` | environment default |
| `sophon-cli run` | `--write-tool on\|off` | environment default |
| Terminal-Bench adapter | agent kwarg `write_tool=True` (`--ak write_tool=true`) | off |

The command-line value wins over the environment. The adapter always passes `--write-tool on` or
`off`, so a container never reads a default of its own.

The size cap is `SOPHON_TASK_WRITE_MAX_BYTES`. The default is 256 KiB (262144 bytes). A value that
is not a positive whole number stops the run before any attempt starts.

The report records the switch: `harness.write_tool` in an eval report, and `run.write_tool` in a
`sophon-cli run` result. Each holds `enabled` and `max_bytes` (`null` when off). `write_file`
appears in the tool and allow lists of the harness spec only when the switch is on.

## The call

```json
{"path": "src/pkg/mod.py", "content": "def f():\n    return 1\n"}
```

- `path` is relative to the current folder, or absolute inside the project folder.
- `content` is the complete new text. It is saved as UTF-8 with its line breaks as given. A
  literal backslash-n stays two characters.
- Missing parent folders inside the project are created. An existing file is overwritten.
- The result is one line: `wrote 24 bytes to src/pkg/mod.py (created)`, or `(replaced)`.

The tool is not a shell command, so the harness performs the write itself. It enforces the policy
below itself. It is never weaker than the sandbox the session runs under.

## Policy

Every write is checked before it touches disk, by `src/integrations/shell/write_policy.py`.

1. **Inside the project.** The path is resolved with every symlink followed, at every component.
   The result must be inside the project folder. `..` out of the project, an absolute path
   outside, `~`, a file symlink to a target outside, and a folder symlink that leads outside are
   all refused.
2. **No protected names, at any depth.** `.sophon`, `.git`, `.claude`, `.cursor`, `.codex`, `.env`
   and `.env.*` are refused, whether the name is in the path as written or appears after links
   are followed. A name that only contains `env`, such as `environment.py`, is allowed.
3. **Read-only profile.** A session whose sandbox is `read-only` refuses every write. A `vm`
   profile is an error, because its folder is not the host folder.
4. **Root rules under `workspace-write`.**
   - A new entry at the project root is refused when `--root-create` is `strict` (the default).
     The refusal line is the same one the shell gets (`harness: sandbox rule root-create: ...`).
     With `--root-create allow`, a new plain root file or folder is allowed.
   - A new root name the root guard protects (the `setup.py`, `Makefile`, `.github`, `.envrc`
     family, see `integrations/shell/root_guard.py`) is refused under either setting.
   - A top-level entry that is a symlink is refused, because the sandbox grants no write through a
     link at the root.
   - Existing files are replaced as the shell may replace them. An existing `pyproject.toml` is
     not refused by a root rule.
5. **Not a folder, not the project folder itself.** A path that names a folder is an error.

A refusal is a result the model reads, with the rule and the harness line. It is counted per path
in the same refusal guard as shell refusals (`RefusalGuard`, limit 3). The guard is per turn: in an
eval attempt that is the whole attempt. After three refusals of one path, the next call to that
path is stopped with the count and not run again, as long as the policy still refuses it.

Protected names are not a configuration. They are the same names the sandbox protects from the
shell.

## Permissions

`write_file` is in the harness gate's set of tools that ask (`src/harness/gate.py`, `GATED_TOOLS`).
A call asks unless an allow rule covers it. The eval and the headless run allow it only when their
switch is on, because nobody answers a prompt in those runs. With the switch off the tool is not
offered, and a call to it is an invalid tool call.

## Event log

Each call that reaches the policy writes one `file.write` event, when the session has an event log
(see [event-log.md](../reference/event-log.md)):

```json
{"type": "file.write", "data": {"path": "src/pkg/mod.py", "bytes": 24, "outcome": "created", "reason": {"text": "", "truncated": false, "chars": 0}}}
```

`outcome` is `created`, `replaced`, `refused` or `error`. `reason` is the refusing rule for a
refusal, or the error text, capped like other event text. The content of the file is never logged.
The `tool.call` event for `write_file` carries `path` and `content_bytes` in place of `content`.

## What it does not do

- No edit, patch or delete. Each call replaces a whole file.
- No write outside the project folder, through any link, or to a protected name.
- No write in the chat. The chat keeps `editor_propose_edit`.
- No write in a `vm` or `read-only` profile.
- No change to the shell tools. `shell_exec` keeps its sandbox rules.

## Measuring it

The tool changes agent behaviour, so it is measured with `/eval agent`, not with unit tests. Run
the same suite twice, changing only the switch:

```text
/eval agent all 3 --write-tool on
/eval agent all 3 --write-tool off
```

Or from the shell:

```bash
uv run sophon-cli eval-agent --backend lmstudio --model MODEL --tasks all --attempts 3 --write-tool on
uv run sophon-cli eval-agent --backend lmstudio --model MODEL --tasks all --attempts 3 --write-tool off
```

Compare the pass rate first, then the rounds, the invalid call rate, and the refusals in the
transcripts. The two `harness` blocks in `results.json` differ only in `write_tool` and in the
tool and allow lists that follow from it.

## Code

| File | Role |
| --- | --- |
| `src/integrations/shell/write_policy.py` | The policy: paths, protected names, root and profile rules |
| `src/integrations/shell/write_file.py` | The tool schema, the switches, the write, the event fields |
| `src/integrations/shell/refusal.py` | `refusal_for`, and `RefusalGuard.blocked_write` |
| `src/eval/agent/tools.py` | `task_tools` and `task_allow_rules`: the tool set for a switch value |
| `src/cli/agent_runtime.py` | The per-path refusal guard for `write_file` calls |
