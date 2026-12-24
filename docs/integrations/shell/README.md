# Chat shell tools

Enable local filesystem navigation and shell execution inside sophon chat (LM Studio tool loop). Same runner as the Editor Terminal tab.

## Setup

In `.env`:

```text
SOPHON_SHELL_TOOLS=1
# SOPHON_SHELL_TIMEOUT_S=60
```

Restart chat. Check with `/tools`. `/permissions` lists allow/ask/deny. `/mode agent` is required for `shell_exec` (plan and chat deny it).

If Obsidian tools are also enabled, vault_* and shell_* are available in the same session. Harness mode is separate from tool packs.

## Tools

| Tool | Role |
|------|------|
| `shell_pwd` | Current working directory |
| `shell_cd` | Change directory (empty → home) |
| `shell_ls` | List directory |
| `shell_read` | Read text file (truncated) |
| `shell_exec` | Run a command (PowerShell on Windows) |

Only while the active sandbox profile is a VM, the model also gets tools that act on that VM from outside the guest:

| Tool | Role |
|------|------|
| `vm_screenshot` | Whole display to a new PNG under `data/vm/` |
| `vm_type`, `vm_key`, `vm_click` | Keyboard (US layout) and pointer |
| `vm_reboot` | Reboot and wait, with a report when the guest stays away |
| `vm_snapshot`, `vm_restore`, `vm_snapshots` | Checkpoints of disk and memory |

Each asks first until an allow rule names it; the prompt shows the arguments as plain text, such as the whole text `vm_type` would type (at most 500 characters per call). The same verbs exist as `/vm` commands. Worked example: entry 8 in [reference/sandbox-workflows.md](../../reference/sandbox-workflows.md).

Interactive shell typing lives in the Editor Terminal tab. Chat uses tool calls through the model.

Command output longer than 12,000 characters reaches the model as its first 3,900 and last 7,800 characters, about 12,000 in all with a marker between them. The marker names the file that holds the full output: `.sophon/tool-output/shell-<ns>.txt` in the workspace, with secrets redacted. The end is kept because test and build failures print last.

The full files stay under `.sophon/tool-output/` until they are pruned. After each save, sophon removes files older than 14 days and then the oldest files while the folder is over 200 MB. The file the running session just wrote is never removed. Change the limits in `.env`; `0` turns a limit off:

```text
# SOPHON_TOOL_OUTPUT_MAX_AGE_DAYS=14
# SOPHON_TOOL_OUTPUT_MAX_MB=200
```

The LM Studio tool loop is capped at 25 rounds by default. Change it in chat with `/tool-rounds N` or `/unlimited`. Persist with `SOPHON_TOOL_MAX_ROUNDS` in `.env` (`unlimited` removes the cap).

## Sandbox

`shell_exec` runs inside the active sandbox profile. On Linux and WSL that is bubblewrap with Landlock inside; the Windows TUI goes through WSL. Install bubblewrap once: `sudo apt install bubblewrap`.

Bind a local model to a sandbox in `.sophon/harness.yaml`:

```yaml
sandbox: workspace-write
sandboxes:
  reader: {backend: bwrap, workspace: ro, net: none, tools: ["shell_*", "editor_read"]}
assign:
  - {model: "hf:*", sandbox: reader, lock: true}
```

`/sandbox` shows the active profile and why it applies, `/sandbox list` all profiles and bindings. `/sandbox enter [NAME]` lets you type commands inside a sandbox yourself; `/sandbox leave` or `!` returns to chat. Worked examples: [reference/sandbox-workflows.md](../../reference/sandbox-workflows.md). Full contract: [direction/sandbox.md](../../direction/sandbox.md).
