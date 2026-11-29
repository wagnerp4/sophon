# Sandbox workflows

Worked examples of sandboxed work in sophon, each with the profile it needs and the commands that drive it. Copy the closest one when you need a new workflow. Contract and internals: [direction/sandbox.md](../direction/sandbox.md).

Checked on 2026-11-29 (WSL Debian, bubblewrap and Landlock, KVM). Entries 1 to 6 were exercised through the chat command layer and the real backends, without a model in the loop. Entry 7 depends on a model driving the spawn and has not been run end to end. Entry 8 is planned.

## Before any of them

| Need | How |
| --- | --- |
| Shell tools on | `SOPHON_SHELL_TOOLS=1` in `.env`, restart chat |
| The model may act | `/mode agent` |
| Confinement backend | Linux and WSL: `sudo apt install bubblewrap`. Windows TUI: the same, inside the WSL distro named by `SOPHON_WSL_DISTRO` |
| VM profiles | QEMU in WSL. For speed: `sudo modprobe kvm_intel && sudo chmod 666 /dev/kvm` |

Profiles and bindings go in `.sophon/harness.yaml` (shared) or `.sophon/harness.local.yaml` (yours, kept by `deploy-windows`). Commands used everywhere:

| Command | Does |
| --- | --- |
| `/sandbox` | Active profile, its mode and backend, why it applies, the model route |
| `/sandbox list` | All profiles and bindings, invalid ones with the reason |
| `/sandbox NAME` | Switch for this session. Refused while a locked binding matches |
| `/sandbox default` | Drop the session switch |
| `/permissions` | Policy files, rules, active sandbox |
| `/tools` | Tools the model is offered right now |

## 1. Read-only review by a local model

The model reads the project and reports. It cannot change a file, reach the network, or see `.env`.

```yaml
sandboxes:
  reviewer: {backend: auto, workspace: ro, net: none, tools: ["shell_*", "editor_read"]}
assign:
  - {model: "hf:*", sandbox: reviewer, lock: true}
```

| Command | Does |
| --- | --- |
| `/model gemma4_12b_it` | Loads the model. The status line switches to `sbx=reviewer` |
| `/tools` | Shows 6 tools instead of the full set |
| Ask: "review src/harness for bugs" | `shell_ls`, `shell_read`, `shell_exec` run inside the sandbox |
| `/sandbox full` | Refused: the binding is locked |

Expect: reads work, every write ends in `Read-only file system`, `cat .env` in `Permission denied`.

## 2. Build and test offline

The model runs the test suite and formatters. Writes stay inside the workspace.

```yaml
sandboxes:
  builder: {backend: auto, workspace: rw, net: none, limits: {timeout_s: 300}}
assign:
  - {model: "lmstudio:*", sandbox: builder}
```

| Command | Does |
| --- | --- |
| Ask: "run the tests and fix what fails" | `shell_exec` runs `python -m unittest` confined. Edits still arrive as proposals in Review |
| `/sandbox` | Shows `builder (mode workspace-write, backend auto) [binding model=lmstudio:*]` |

Expect: writes outside the workspace, into `.sophon/` and into `.git/` fail. A command is stopped after 300 s with its children. On Linux a new file at the workspace root is refused; inside existing folders it works. Scratch space is `$TMPDIR`.

## 3. Untrusted code in an offline VM

Run something you do not trust at all. It gets a whole machine and no network.

```yaml
sandboxes:
  cage: {backend: vm, net: none, limits: {mem_mb: 4096, cpus: 4, timeout_s: 120}}
```

| Command | Does |
| --- | --- |
| `/sandbox cage` | Switches and boots the VM (about 25 s with KVM) |
| `/vm status` | State, port, net, memory, CPUs, KVM or not |
| Ask, or `/sandbox enter` | Commands run as user `sophon` with passwordless sudo |
| `/vm reset` | Throws the disk away. A clean machine on the next `/vm up` |
| `/vm down` | Stops it |

Expect: `curl` and DNS fail in the guest. The guest cannot see the project: get files in by pasting or creating them there. A VM that was booted with another network setting refuses commands until `/vm down`, `/vm up`.

## 4. Install and try software in an online VM

Like 3, with internet, for `apt install` and downloads.

```yaml
sandboxes:
  lab: {backend: vm, net: full, limits: {mem_mb: 4096, cpus: 4}}
```

| Command | Does |
| --- | --- |
| `/sandbox lab` | Boots with network |
| `/vm exec sudo apt-get install -y ripgrep` | One command from you, without the model |
| `/vm reset` | Back to clean when done |

Expect: internet works. So do services on the host's own loopback (reachable from the guest as `10.0.2.2`) and the local network. Use it for throwaway machines and reset afterwards.

## Adding a workflow

1. Start from the entry with the nearest profile.
2. Write the profile, then check it with `/sandbox list`: an invalid profile shows its reason there and denies every tool.
3. Run each command once and write down what you saw under Expect, including what fails on purpose.
4. Say which hosts you ran it on. The Windows TUI goes through bubblewrap in WSL without Landlock: confined commands there can still read the home folder and the Windows profile.
