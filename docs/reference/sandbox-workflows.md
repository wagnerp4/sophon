# Sandbox workflows

Worked examples of sandboxed work in sophon, each with the profile it needs and the commands that drive it. Copy the closest one when you need a new workflow. Contract and internals: [direction/sandbox.md](../direction/sandbox.md).

Checked on 2026-11-29 (WSL Debian, bubblewrap and Landlock, KVM). Entries 1 to 6 were exercised through the chat command layer and the real backends, without a model in the loop. Entry 7 depends on a model driving the spawn and has not been run end to end. Entry 8's machine and desktop stack were run through the VM script. Its screen, input and checkpoint verbs were measured on the same host before the last review fixes; those fixes are covered by tests and not yet rerun on a VM.

## Before any of them

| Need | How |
| --- | --- |
| Shell tools on | `SOPHON_SHELL_TOOLS=1` in `.env`, restart chat |
| The model may act | `/mode agent` |
| Confinement backend | Linux and WSL: `sudo apt install bubblewrap`. Windows TUI: the same, inside the WSL distro named by `SOPHON_WSL_DISTRO`. macOS: built in (Seatbelt), for entries 1, 2, 5, 6 and 7; the VM entries (3, 4 and 8) need Linux |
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

Expect: writes outside the workspace, into `.sophon/` and into `.git/` fail. A command is stopped after 300 s with its children. On Linux a new file or folder at the workspace root works by default (`root_create: allow`, bubblewrap with Landlock or bubblewrap alone). A new `.git`, `.env`, `setup.py` or similar is removed when the command exits. Set `root_create: strict` in the profile to refuse new root entries again; on Landlock alone the default runs strict with a notice. Scratch space is `$TMPDIR`.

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
| `/vm down` | Stops it: the guest gets 20 s to power off, then QEMU is ended (`kill -9` only after 10 s more, and only when the pid is QEMU's) |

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

## 5. Step inside yourself

See and do exactly what the model's shell would.

| Command | Does |
| --- | --- |
| `/sandbox enter` | Shell mode inside the active profile |
| `/sandbox enter reviewer` | Inside a named profile, only until you leave |
| type `cat .env`, `ls ~`, `echo x > src/x` | Run inside it, without the 1/2/3 prompt. Deny rules still apply |
| `/sandbox leave` or `!` | Back to chat, previous profile restored |

Expect: the input line names the sandbox. On the Windows TUI you are in bash inside WSL, not PowerShell.

## 6. One policy per model

A local model is confined, a hosted model you trust more is not, and the choice follows `/model`.

```yaml
sandbox: workspace-write
assign:
  - {model: "hf:*", sandbox: read-only, lock: true}
  - {model: "anthropic:*", sandbox: full}
```

| Command | Does |
| --- | --- |
| `/model anthropic:NAME` then `/model gemma4_12b_it` | `sbx=` in the status line follows each switch |
| `/sandbox assign vm` | Binds the current model to `vm` for this session |
| `/sandbox assign ollama:* read-only` | Binds another route for this session. No quotes: slash arguments are not shell-parsed |
| `/sandbox persist` | Writes the session's choices to `harness.local.yaml` |

Expect: resolution order is locked binding, session switch, first matching binding, `sandbox:`.

## 7. Read-only research children

Subagents that search and read, and cannot act. Used by the `research-scout` skill.

```yaml
assign:
  - {agent: research, sandbox: read-only}
```

| Command | Does |
| --- | --- |
| `/skill attach research-scout` | Loads the procedure for a ranked literature search |
| Ask: "find the strongest papers on sandboxing approaches" | The model spawns one `research` child per facet, one at a time |
| `/subagents` | The last child run |

Expect: a child never runs looser than its parent, whatever the binding says.

## 8. Desktop development VM

A Debian 13 machine with a display, for building a Wayland compositor. The model works inside over ssh and sees and drives the display from outside. Checkpoints roll the machine back when a build breaks it.

```yaml
sandboxes:
  desk:
    backend: vm
    vm: desk
    image: debian
    display: true
    net: full
    limits: {mem_mb: 4096, cpus: 4, disk_gb: 30}
```

`vm:` gives the profile its own machine and disk, apart from the default VM. `display` adds a virtual GPU and an absolute pointer.

Set up once:

| Command | Does |
| --- | --- |
| `/sandbox desk` | Switches. `/vm` now acts on the VM named `desk` |
| `/vm up` | Boots. The first boot downloads the Debian image (420 MB) |
| `/vm provision desktop` | Installs sway, a terminal, wlroots 0.18 headers and a build toolchain |
| `/vm exec sudo systemctl start sophon-desktop` | Starts the desktop session on the virtual display |
| `/vm snapshot clean` | Checkpoint to return to |

Work, as commands for you and as tools for the model:

| Command | Tool | Does |
| --- | --- | --- |
| `/vm screenshot [FILE.png]` | `vm_screenshot` | Whole display to a new PNG under `data/vm/`, or to the file you name in a folder that exists |
| `/vm type TEXT` | `vm_type` | Types on the VM's keyboard, US layout, at most 500 characters at once. In the tool a newline presses Enter |
| `/vm key COMBO` | `vm_key` | One combination: `super+ret`, `ctrl+alt+f2`, `esc` |
| `/vm click X Y [BUTTON]` | `vm_click` | Click at a pixel, top left is 0,0 |
| `/vm reboot [--hard]` | `vm_reboot` | Reboots and waits for the guest. `--hard` resets without asking it |
| `/vm snapshot NAME` | `vm_snapshot` | Checkpoint of disk and memory. A name that is taken is refused |
| `/vm restore NAME` | `vm_restore` | Back to a checkpoint. Work since then is lost |
| `/vm snapshots` | `vm_snapshots` | Checkpoints and their size |
| `/vm forget NAME` | none | Deletes a checkpoint. Yours only |
| `/vm reset` | none | Clean disk. Checkpoints and the desktop stack go too. A VM built from another image is rebuilt from the profile's |

Checkpoint names start with a lowercase letter, then letters, digits and hyphens.

Expect, measured on the KVM host:

- First boot to ssh 45 s, later boots about 10 s, provisioning 75 s. 28 GB free in the guest.
- Screenshots, keys and clicks take about 0.1 s each. They do not need the guest's cooperation: a screenshot of a guest without ssh showed its login console.
- A checkpoint takes about 1 s and 450 to 650 MB. A restore takes 3 s and brings the running machine back, open windows included.
- Reboot returns after 12 to 16 s. When the guest does not answer ssh within 90 s you get the end of the boot log, a screenshot under `data/vm/` and the next steps. `/vm restore` works from there.
- Keys sent right after the desktop session starts are lost: give the compositor a second or two.
- The desktop session runs whatever command is in `~/desktop/compositor` (sway at first) and never starts at boot, so a broken build cannot block a reboot. Software rendering only.
- A checkpoint's memory loads only into a VM booted with the same settings and acceleration. Otherwise `/vm restore` says so, rolls the disk back and boots.
- The `vm_*` tools exist only while a VM profile is active, and each asks first (1 this time, 2 allow-list, 3 decline). The prompt shows the arguments as plain text with control characters escaped: the whole text to type, the checkpoint to restore. Answering 2 once per tool, or listing them under `permissions.allow` in `.sophon/harness.local.yaml`, lets a model drive the desktop unattended. Plan and chat mode refuse the six that change the VM.
- Screenshots stay in `data/vm/` (git-ignored) until you delete them; each is a full PNG.
- Every verb carries the profile's network: switching to a `net: none` profile while this VM runs online refuses `vm_type`, `/vm key` and the rest until `/vm down` and `/vm up`.

The model sees the image `vm_screenshot` made, and a watchdog screenshot, when it takes images ([integrations/vision](../integrations/vision/README.md)). Gemma 4 12B got layout and focus right and misread small terminal text, so read text through the shell tools.

`net: allowlist` and credential handover are still open. Design: vault note `Projects/Selfmade/Sophon/Harness/Desktop Sandbox`.

## Adding a workflow

1. Start from the entry with the nearest profile.
2. Write the profile, then check it with `/sandbox list`: an invalid profile shows its reason there and denies every tool.
3. Run each command once and write down what you saw under Expect, including what fails on purpose.
4. Say which hosts you ran it on. The Windows TUI goes through bubblewrap in WSL without Landlock: home and the Windows drives are emptied there, but the read allow-list outside them is Landlock's alone, so `/etc`, `/opt` and `/srv` stay readable.
