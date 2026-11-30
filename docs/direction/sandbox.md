# Sandbox profiles and assignment (`/sandbox`)

Umbrella: [next-sandbox-engine.md](next-sandbox-engine.md). Policy: [harness.md](harness.md). Children: [subagents.md](subagents.md). Model runtime: [engine.md](engine.md).

A sandbox is the world a model acts in. Today it is one session flag that reroutes `shell_exec`. Intended: a named profile, bound to a model route or an agent type, that every side-effecting tool runs through.

```text
Profile   = (backend, fs, net, tools, limits)       a named world
Binding   = model route | agent type -> profile     who lives in it
Guarantee = what a backend can enforce              a missing one fails closed
```

Two things can be assigned. The vault note keeps them apart, and so does this plan.

| Assigned | Meaning | Spec |
| --- | --- | --- |
| Actions | Where a model's tool calls land | this file |
| Runtime | Where the weights and model code execute | [engine.md](engine.md) step 9 |

## Current behavior

After steps 1 to 10 (PRs #7 to #9, 2026-11-30). WSL checkout: Debian 12, kernel 6.18, Landlock ABI 7, bubblewrap 0.8.

- Named profiles (`sandboxes:`) and bindings (`assign:`) in `harness.yaml`. The profile follows the model route and is re-resolved on every tool call, so `/model`, `/backend` and `/energy` switches apply at once. The status line shows `sbx=NAME`.
- All `shell_*` tools run inside the active profile. In full mode the read tools stay host-side Python. Other packs (editor, vault, search) act on the host as before: editor writes still go through Review.
- `/sandbox enter [NAME]` puts the human in shell mode inside the profile, `/sandbox leave` (or `!`) returns and restores the previous override.
- Linux: bubblewrap outside, the Landlock launcher (`src/integrations/shell/landlock.py`) inside. Either runs alone when the other is missing. No bubblewrap on a WSL distro with interop on, or neither backend: `error: sandbox unavailable`.
- Windows TUI: bubblewrap through `wsl.exe -d $SOPHON_WSL_DISTRO`, no Landlock layer.
- A workspace on a Windows drive (9p) skips Landlock: its rules do not match below the mount root. bubblewrap alone handles it.
- Children inherit the parent's profiles, bindings and override, and never run looser than the parent.
- A broken profile, or a name that is not a profile, denies every tool with the reason. It never falls back to `full`.
- `tools:` and `net: none` remove tools from the model's schema and deny them at execution. Commands the human types in shell mode skip the 1/2/3 prompt inside a confined profile; deny rules still apply.

| Probe | Linux (bwrap + Landlock) | Windows TUI (bwrap) |
| --- | --- | --- |
| Write outside workspace, truncate outside | denied | denied |
| Write `.sophon/*`, `.git/*`, create `harness.local.yaml` | denied | denied |
| New entry at the workspace root | denied | allowed |
| Read `.env` at the workspace root (file and inherited env vars) | denied | denied |
| Read a `.env` in a subfolder | allowed | allowed |
| Read rest of home, `~/.ssh` | denied | denied |
| Read Windows profile under `/mnt/c` | denied | denied |
| `$(...)` and backticks stay inside | yes | yes, since the fix below |
| Start Windows programs | denied | denied |
| Signal outside processes | denied | denied |
| TCP / UDP | denied | denied |
| `/dev/null`, private `/tmp` | work | work |
| Overhead per command | about 20 ms | about 130 ms |

Landlock running alone (no bubblewrap) leaves open what bubblewrap closes: UDP, and pathname unix sockets such as `docker.sock`. `SOPHON_SANDBOX_READ` (paths separated by `:`) adds directories a confined command may read, for tools that live outside the usual places.

The Windows column was re-run from the Windows Python against the real WSL on 2026-11-30. Until then it was wrong in one way that mattered: `wsl.exe -- CMD` hands the command line to a shell before the command starts, and that shell expanded `$(...)`, `$VAR` and backticks of a confined command outside bubblewrap. `shell_exec: echo $(cat ~/.ssh/id_ed25519)` read the key from a confined profile, and a Windows program inside `$(...)` started. Arguments to the VM script were run the same way. Both routes now use `wsl.exe --exec` with the argv base64-encoded (`wsl_exec_argv` in `sandbox.py`). Any tree deployed before commit `fb98113` has the fault. Linux was not affected.

vm: KVM works (boot to ssh in 25 s), every shell tool sees the VM's disk, and one reused ssh connection makes a call about 22 ms. `net: none` boots the guest with no route or DNS. The port moves up from 2222 when that is taken. No workspace share yet. `net: full` gives the guest unrestricted egress, the host's loopback services included. `shell_exec` is auto-allowed.

## Locks

1. Fail closed. A profile names the guarantees it needs. If no available backend provides them, the call errors with the missing piece and the install hint. Never fall back to `full`.
2. Profiles and bindings are human-written (yaml or slash). No tool can change them. Policy files stay unwritable from inside every backend.
3. The sandbox is the tool world. In a confined profile, a tool that touches files, processes, or sockets runs through the executor or leaves the schema.
4. A child never gets a looser profile than its parent.
5. Existing mode names stay valid as built-in profiles. Old yaml keeps working.
6. The Review gate stays. Project writes from a vm profile still arrive as `editor_propose_edit` unless the profile shares the workspace `rw`.
7. Docker stays out until it has its own spec. Landlock, bwrap and QEMU cover this machine without a daemon.
8. Each substep is one commit of about 150 changed lines, test included.

## Shape

```yaml
sandbox: workspace-write          # default profile
sandboxes:
  reader:
    backend: auto                 # auto | bwrap | landlock | vm | full
    workspace: ro                 # ro | rw (confined backends only)
    description: local models read only
    net: none                     # none | full | allowlist. Not full: drop web_search, Gmail, Drive, arXiv, GitHub, Overleaf
    tools: ["shell_*", "editor_read", "vault_*"]   # glob allow-list, empty = all
  scratch:
    backend: vm
    net: none                     # vm: the guest itself is offline. allowlist with allow: [hosts] lets named sites through
    limits: {mem_mb: 4096, cpus: 4, timeout_s: 120}   # mem_mb and cpus need backend vm
assign:
  - model: "hf:*"                 # backend:model glob, case-insensitive
    sandbox: reader
    lock: true                    # /sandbox cannot change it while it matches
  - agent: research               # subagent type
    sandbox: read-only
```

Built-in profiles: `full`, `workspace-write`, `read-only`, `vm`. They cannot be redefined. The route is `backend:model`: the server model name, or the preset (else the folder name) for `hf`. `net: engine` is rejected until the engine exists. The shell is offline in every confined backend whatever `net` says; `net` governs the tool packs.

Resolution order: locked binding, `/sandbox NAME` session override, first matching binding (session bindings first, then `harness.local.yaml`, then `harness.yaml`), `sandbox:`. A child takes its parent's active profile as a floor.

```text
/sandbox                     profile, mode, backend, source, route
/sandbox NAME                session override. Refused under a locked binding
/sandbox default             clear the session override
/sandbox list                profiles (active marked, invalid with reason) and bindings
/sandbox assign [ROUTE] NAME session binding, current route when ROUTE is left out
/sandbox persist             write override and session bindings to harness.local.yaml
/sandbox enter [NAME]        human shell mode inside the profile (NAME until leave)
/sandbox leave               back to chat, previous override restored
/sandbox check               confinement self-test (step 10)
```

| Backend | Write confine | Read confine | Policy files | Net | Limits | Needs |
| --- | --- | --- | --- | --- | --- | --- |
| `landlock` | yes | allow-list of roots | per-entry rules, no new top-level entries | TCP ports, not UDP | rlimit | ABI 4+, nothing to install |
| `bwrap` | yes | tmpfs over home | ro-bind | none or host | rlimit, cgroup when a user systemd exists | `bubblewrap` |
| `vm` | own disk | sees only the share | not shared | `restrict=on` plus one forwarded port | hard mem, cpu, disk | QEMU, KVM for speed |
| `full` | none | none | harness rule only | host | timeout | nothing |

Landlock port rules were probed here: connect to the allowed port succeeds, any other TCP connect or bind gets EACCES, UDP still leaves. `net: none` therefore needs a network namespace (bwrap, or `unshare --net`, which works rootless on this kernel).

Windows TUI: confined backends run inside WSL through `SOPHON_WSL_DISTRO`, as they do today. Native Windows confinement is out.

`net: engine` means the one reachable socket is the local model endpoint. landlock: a connect rule for that port. bwrap: `--unshare-net` plus the engine's unix socket bound in. vm: `restrict=on` and a reverse forward over one persistent ssh control connection, which also removes the per-command handshake.

Desktop VM (branch `desktop-vm`, step D1 of the vault note `Harness/Desktop Sandbox`): a profile can name its own VM (`vm:`), pick `image: debian` (Debian 13, the full "generic" image, whose kernel has the virtio GPU driver), ask for a `display` and set `limits.disk_gb`. Every VM has a QEMU control socket (`qmp.sock`) for screenshots, input and reset from the host. `/vm provision desktop` installs sway, wlroots 0.18 headers and a toolchain, and a `sophon-desktop` service that cannot start at boot. Checked: sway on the virtual display, a host-side screenshot of it, and a reboot from inside after which the ssh control connection came back by itself in about 25 s. VM disks run with `cache=unsafe` (`SOPHON_VM_DISK_CACHE` overrides): synced writes through the WSL disk image were below 1 MB/s. Not built: `net: allowlist`.

Control from outside (steps D2 and D3): `/vm screenshot|type|key|click|reboot` and `/vm snapshot|restore|snapshots|forget`, with `vm_*` tools for the model that exist only in a vm profile. They go through QEMU's control socket (`src/integrations/shell/qmp.py`, run by the VM script), so they work when the guest does not answer. Snapshots are internal qcow2 snapshots: with memory when the VM runs (save 1 s, restore 3 s), disk only when it is stopped. `reboot` and `restore` wait for a new boot to answer ssh; after 90 s without one they return the boot log tail and a screenshot. Checked by disabling ssh in the guest: the watchdog reported, the restore brought the machine back.

Allow-list (step D4): `net: allowlist` with `allow: [hosts]` on a vm profile. The guest boots as with `none`, without route or DNS, plus one forward inside the VM's network for which QEMU starts `src/integrations/shell/netproxy.py` per connection, so nothing listens on the host. The proxy refuses hosts off the list, ports other than 443 (CONNECT) and 80, and names that resolve to a private address; it logs every request to the VM's `proxy.log` (`/vm net`). Checked on the Debian VM with curl, apt, git and a set of bypass attempts.

Credentials (step D5): `credentials: [{host, env, header?, scheme?, user?}]` on an allow-list profile. The guest asks such a host over plain http; the proxy sets the header from sophon's `.env`, read at request time, and speaks verified https upstream. No TLS interception and no certificate in the guest. The guest gets a git `insteadOf` rule per host and nothing else. Checked with a dummy value against an echo service, and git through a route; not with a real token.

Seeing (step D6): the file `vm_screenshot` writes, and the watchdog's screenshot, go to the model with the tool result ([integrations/vision](../integrations/vision/README.md)).

## Substeps

1. Done. Landlock correctness. Typed syscall arguments, ABI probe, `no_new_privs`, handled set chosen by ABI (write rights, TRUNCATE, REFER). `read-only` handles write rights. Forked-child tests, skipped when the ABI is 0.
2. Done. Read confinement and policy files under Landlock. Readable-roots allow-list (system dirs, workspace entries). Write rules per top-level workspace entry, skipping `.env`, read-only for `.sophon`, `.git`, `.claude`, `.cursor`, `.codex`. TCP rules from ABI 4, signal scope from ABI 6. Also shipped: bubblewrap hardening (all namespaces, fresh `/dev`, `/proc`, `/tmp`, `/run`, which removes WSL interop), secret env vars dropped, own session and scratch dir per command, group kill on timeout.
3. Done. Inheritance. `clone_child_session` carries `sandbox` and the override. `SOPHON_WSL_DISTRO` in `sandbox.py`. Test: the child of a `read-only` parent is `read-only`.
4. Done. `SandboxProfile`, yaml parser, built-ins, `choose_layers(backend, host)`. Pure functions. Table tests include the fail-closed rows.
5. Done. Bindings. `assign:` parser, `resolve_profile(route, agent_type, session)`, the `/sandbox` verbs, re-resolve on model switch, HUD `sbx=NAME`. Also `/sandbox default` and the child floor.
6. Done. Executor seam. `SandboxExecutor.run / read_text / list_dir / chdir` with host, landlock, bwrap and vm implementations. All `shell_*` tools go through it. Removes the vm split view and its system-hint caveat. Shipped as command execution through the runner (`integrations/shell/executor.py`) rather than one class per backend, so each backend's guarantees apply unchanged.
7. Done. Tool filter and net policy. `tools:` globs filter the schema and deny at execute. `net: none` drops the network packs (`web_search`, arXiv, GitHub, Google). Reuses `filter_child_tools`.
8. Done, except the share. VM hardening in `sandbox-vm.sh`. `restrict=on`, ssh control connection with the engine reverse forward, workspace share `ro|rw` (9p first, rsync over ssh if the guest kernel lacks it), per-session qcow2 overlay so reset is instant, KVM hint in `/vm status`. Shipped: restrict=on via `net: none`, the ssh control connection (no engine forward until the engine exists), limits, free-port choice, net mismatch refusal. The overlay reset and KVM hint already existed. The workspace share became a copy: `/vm push [FOLDER]` sends what git tracks or would track, minus `.env` files, as a tar stream over ssh. A 9p share would have exposed `.env` inside the VM. There is no way back out yet.
9. Done, in part. bwrap refresh. The home directory and `/mnt` are empty in the sandbox, with the tool directories, the git config, the running interpreter and PATH entries inside the home directory bound back read-only. The Windows route starts from a fresh environment. Not done: a memory cap through `systemd-run --user --scope`, and the engine socket, which waits for the engine.
10. Done. Trace and self-test. A tool call's trace carries `sandbox=profile/backend`. `/sandbox check [NAME]` runs probes through the runner the model's commands use (`src/harness/sandbox_check.py`): read and write outside the workspace, `$(...)` and backticks, the policy folder, `.env`, `~/.ssh`, a direct connection out, a Windows program. It holds 9 of 9 here and from the Windows Python, and reports the `$(...)` probe as failed with the call form used before `fb98113`.

Steps 1 to 10 are done, apart from the memory cap. Step 6 is the largest and may split in two commits.

## Done when

- `/sandbox check` passes here for `read-only`, `workspace-write` and one vm profile.
- `/model` to a bound route switches the profile and the HUD shows it.
- In a vm profile `shell_ls` and `shell_exec ls` show the same tree.
- A locked binding cannot be loosened from chat. A child cannot run looser than its parent.
- Unit tests cover resolution, fail-closed, inheritance and the Landlock probes.

## Out

- Docker / Podman backend. The CLI is installed, the daemon is not running, and it needs its own spec.
- `net: allowlist` for bubblewrap and Landlock profiles. It exists for VMs (below).
- Native Windows confinement (restricted tokens, AppContainer).
- Firecracker, VM pools, multi-machine. Tiers 2 and 3 of the vault brainstorm.
- MCP stdio servers inside a profile. Lands with [next-mcp-stdio-scrape.md](next-mcp-stdio-scrape.md).

## Host setup (human, once)

```bash
sudo apt install -y bubblewrap        # done 2026-11-28
sudo modprobe kvm_intel               # done, lost on wsl --shutdown
sudo chmod 666 /dev/kvm               # still needed: the device is root-only
```

To keep KVM across restarts, add `modprobe kvm_intel; chmod 666 /dev/kvm` to the `command=` line under `[boot]` in `/etc/wsl.conf` (untested). The section takes one `command`, so append to an existing one with `;`. Without KVM a VM still works in emulation: boot to ssh took 30 s instead of 10 s on 2026-11-30, and a snapshot saved under KVM does not load its memory there.

## Relation to vault notes

- `Sophon/Harness/Desktop Sandbox`: design for a VM with a display (screenshots, input, reboot, snapshots, allow-list egress, credential handover). Not scheduled yet. Runnable workflows: [../reference/sandbox-workflows.md](../reference/sandbox-workflows.md).
- `Systems Engineering/Sandboxing`: model server on the host, agent in a box that reaches one port. That is `net: engine`.
- `Sophon/Harness/Sandbox` (agent VM brainstorm): Option C, one VM per session, is the vm backend. Its Tier 1 is steps 6 and 8.
