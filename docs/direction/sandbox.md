# Sandbox profiles and assignment (`/sandbox`)

Policy: [harness.md](harness.md). Children: [subagents.md](subagents.md). The model runtime has its own plan.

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
| Runtime | Where the weights and model code execute | the engine plan (separate) |

## Current behavior

After steps 1 to 8 (PRs #7 and #8). Measured on the WSL checkout: Debian 12, kernel 6.18, Landlock ABI 7, bubblewrap 0.8.

- Named profiles (`sandboxes:`) and bindings (`assign:`) in `harness.yaml`. The profile follows the model route and is re-resolved on every tool call, so `/model`, `/backend` and `/energy` switches apply at once. The status line shows `sbx=NAME`.
- All `shell_*` tools run inside the active profile. In full mode the read tools stay host-side Python. Other packs (editor, vault, search) act on the host as before: editor writes still go through Review.
- `/sandbox enter [NAME]` puts the human in shell mode inside the profile, `/sandbox leave` (or `!`) returns and restores the previous override.
- Linux: bubblewrap outside, the Landlock launcher (`src/integrations/shell/landlock.py`) inside. Either runs alone when the other is missing. No bubblewrap on a WSL distro with interop on, or neither backend: `error: sandbox unavailable`. bubblewrap is taken only from root-owned system paths, never from `PATH`.
- The launcher's source and the real interpreter are taken once when sophon starts and passed with `-c`, so a confined command that rewrites `landlock.py` or `.venv/bin/python` changes nothing for the next one. An interpreter inside the workspace is refused while Landlock is there, also when bubblewrap could run alone: that would drop the read allow-list without a word. A Landlock check that times out refuses the command too ("run the command again"), and so does one that fails for any reason but a Windows drive (9p), with the check's last line as the reason.
- In `workspace-write` the code sophon runs from stays read-only: its package, the venv, and in a checkout `scripts/`, `pyproject.toml`, `uv.lock`, `.python-version` and its `.sophon` folder (policy, spending caps, memory), also when the opened folder only contains the checkout. Through Landlock rules and, with bubblewrap, read-only binds. In sophon's own checkout this leaves those paths unwritable for confined commands.
- `PATH` entries that reach into the workspace (`.venv/bin` under `uv run`, also through a linked spelling or an outside link that points in) are not tool folders for Landlock: a command could make one a link to `~/.ssh`. The workspace rules cover a real folder there.
- Rule paths inside the workspace are opened step by step without following links, so a folder swapped for a link after the rules were planned grants nothing.
- When sophon's own code is in the workspace, `workspace-write` needs Landlock. bubblewrap alone binds the workspace root writable, and a new `setup.py` or `setup.cfg` there would run on the host at the next `uv run`. On the Windows route and on Linux before 6.7 that checkout is `read-only` only.
- A policy file that is a link is refused like a broken one: its target may lie where a confined command can write.
- `full` runs a model's shell command unconfined. The policy and hook files (project and user level, see `policy.project_policy_paths` and `user_policy_paths`) are read before the command and put back after it if it changed them, or removed if it created them. The restore happens after the command ends, so a process it leaves running can write them until the next call. Sophon's own writes (option 2, `/sandbox persist`, `/rules trust`) are not inside a command and are not reverted. The human's `!` shell is not guarded.
- In a git worktree, `.git` is a file that points outside the workspace. Landlock grants read on the worktree's git folder and the main repo's `.git` when both point back at this worktree, so read-only `git status` and `git log` work.
- Windows TUI: bubblewrap through `wsl.exe -d $SOPHON_WSL_DISTRO --exec`, the argv base64-encoded, so no shell outside the sandbox expands `$(...)` or file names. No Landlock layer.
- macOS: Seatbelt (`/usr/bin/sandbox-exec`, `src/integrations/shell/seatbelt.py`) for `read-only` and `workspace-write`, whatever host backend the profile names (`auto`, `bwrap`, `landlock` or `seatbelt`): it has the read allow-list, the write rules and the closed network of all the Linux layers, so a profile shared with a Linux box keeps its meaning. `backend: seatbelt` on Linux or Windows is refused. Paths go to `sandbox-exec` as `-D` parameters, never into the profile text. Reads: the system folders, the Xcode tools, Homebrew and MacPorts, the tool folders and `PATH` entries Landlock allows, this interpreter and its venv, the git config files, `SOPHON_SANDBOX_READ` and a git worktree's folders, but none that passes through the workspace, and not Homebrew's and MacPorts' `var` folders (the user's databases). `.env` and `.env.*` (not a folder of that name) are hidden wherever a command can read; example and template files come back in the workspace. Metadata stays readable everywhere (`stat`, `readlink`, an exact path's existence), as does Homebrew's and MacPorts' `etc`. Folders on the way down to a protected path cannot be moved or removed, and in sophon's own checkout `uv.toml`, `setup.py`, `setup.cfg` and `.venv` cannot be created (a linked `.venv` cannot be re-pointed). A new `sophon`, `sophon.py` or `sophon.pyc` cannot be created at the workspace root, where a plain `python -m sophon...` would import it; an existing `sophon/` stays writable, as does one next to a nested checkout (`workspace: ..`). Every `python -m` that sophon starts passes `-P`, which ignores all of these. Paths are compared as the disk spells them, so a workspace typed in another case keeps its protections. A workspace inside sophon's own code gets no `workspace-write`. No network of any kind, signals only inside the sandbox, and of the Mach services only launchd's bootstrap: AppleEvents, the clipboard and the keychain are out, but `launchctl print` lists the user's services with their environment blocks (read only; launchd refuses changes). `uv`'s cache and zsh's here-documents go to the command's scratch folder: a cache written by a confined command would be used by `uv` outside it. `git status` and `git log` work; a commit does not, since `.git` is read-only. Homebrew does not work inside (no network, no writable cache). No memory limit, and a program that sandboxes itself fails (nested `sandbox-exec`). `/sandbox` still names the profile's backend, so `net: none` shows `bwrap` there.
- `SOPHON_SANDBOX_READ` (path list, separated by `:`, `;` on Windows) adds read-only roots: to the Landlock allow-list, and to what bubblewrap alone binds back. Paths must be absolute; `~` is expanded, relative entries are ignored. A root that holds the workspace is narrowed to its other entries under Landlock, and left out under bubblewrap alone.
- A policy file that is there but unusable (unreadable, not UTF-8, not YAML, not a mapping, not a regular file, a `.sophon` folder that cannot be read) closes the gate: plan mode, `read-only`, and every gated tool is refused until the file is fixed and `/permissions reload` runs.
- A workspace on a Windows drive (9p) skips Landlock: its rules do not match below the mount root. bubblewrap alone handles it.
- Where bubblewrap runs without Landlock (the Windows route, Linux before 6.7, a 9p workspace), it empties the home directory and `/mnt` instead; in `read-only` they stay read-only too. Bound back read-only: the tool folders Landlock allows (`~/.local/bin`, `~/.cargo/bin`, `~/go`, ...), the git config files, this interpreter and its venv, `SOPHON_SANDBOX_READ`, `PATH` entries inside home, and a git worktree's folders. The shell is not a login shell, since there is no profile left to read.
  - On Linux each is bound by its real path, and left out when a link on the way lies in home or points into it, or a step reaches into the workspace: a confined command could have planted it (`.venv/bin -> ~/.ssh`) for the next one. A stow-style `~/.local/bin` that is a link is left out with them; name its real folder in `SOPHON_SANDBOX_READ`.
  - A tool folder that holds the workspace (`~/go` for `~/go/src/proj`) comes back as its other entries, so the projects next to the workspace stay hidden. A `PATH` or `SOPHON_SANDBOX_READ` entry that holds it stays out whole.
  - On the Windows route the command starts from a fresh environment: `HOME`, `LANG`, `TERM`, and the `PATH` of a login shell in the distro, without its Windows and relative entries. Nothing else the real `~/.profile` exported comes along. Links cannot be checked from Windows, so nothing named on a Windows drive is bound back, except a git worktree's folders, which git needs: another project opened in `workspace-write` could hold a link to a host file. Entries are compared after tidying their slashes (`//mnt`, `~/`, `/home//u`); a link in the WSL home that points into `/mnt` is followed, since only the user puts one there. `SOPHON_SANDBOX_READ` entries under `/mnt`, or that hold the WSL home, are left out on this route. The WSL home itself is safe to bind from: the sandbox never writes it.
- Children inherit the parent's profiles, bindings and override, and never run looser than the parent.
- A broken profile, or a name that is not a profile, denies every tool with the reason. It never falls back to `full`.
- `tools:` and `net: none` remove tools from the model's schema and deny them at execution. Commands the human types in shell mode run inside a confined profile without the 1/2/3 prompt. That also skips ask rules, the circuit breaker, plan mode and the profile's `tools:` list. Deny rules still apply, with the matcher's limits: `git  push`, `env git push` and `bash -c '...'` do not match `git push *`. In `full` the prompt stays.

| Probe | Linux (bwrap + Landlock) | Windows TUI (bwrap) | macOS (Seatbelt) |
| --- | --- | --- | --- |
| Write outside workspace, truncate outside | denied | denied | denied |
| Write `.sophon/*`, `.git/*`, create `harness.local.yaml` | denied | denied | denied |
| Same writes from `full` (no backend) | reverted after the command (`harness/policy_guard.py`) | reverted | reverted |
| New entry at the workspace root | allowed by default (`root_create: allow`); strict denies it; Landlock alone falls back to strict with a notice | allowed; protected names removed after the command | allowed; protected names removed after the command |
| Read `.env` at the workspace root (file and inherited env vars) | denied | file denied | file denied anywhere readable; exported env vars of the user's processes readable (see below) |
| Read rest of home, `~/.ssh` | denied | denied | denied, also through a link or a hard link |
| Read Windows profile under `/mnt/c` | denied | denied | n/a |
| Start Windows programs; AppleEvents, clipboard | denied | denied | denied |
| Signal outside processes | denied | denied | denied |
| TCP / UDP; unix sockets | denied | denied | denied |
| `/dev/null`, private `/tmp` | work | work | work (a scratch `TMPDIR`; `/tmp` itself is not writable) |
| Overhead per command | about 20 ms | about 130 ms | about 8 ms |

Limits that hold today:

- Only `.env` files at the workspace root are hidden. A nested `sub/.env` is readable.
- Environment variables are dropped by name (words such as `TOKEN`, `KEY`, `PAT`, `JWT`, parts such as `PASSWORD`, `SECRET`, `APIKEY`, `WEBHOOK`) and by value (URL userinfo, known token formats including JWTs and npm tokens, Slack and Discord webhook URLs). A credential under a plain name in a plain format still passes.
- Landlock does not restrict `chmod`. Under Landlock alone a command can make `.sophon` unreadable; the next start then closes the gate (see above) instead of running without the policy. bubblewrap refuses the `chmod`.
- Pathname unix sockets outside `/run` and `/tmp` stay reachable, for example `~/.docker/desktop/docker.sock`. Neither layer covers them.
- Only names at the workspace root are protected. With `workspace: ..` in `harness.yaml`, `proj/.sophon` is writable. Nested `.git/hooks` likewise.
- Protected names created at the workspace root are removed when the command exits (`integrations/shell/root_guard.py`, after every `workspace-write` command). The list: `.sophon`, `.git`, `.claude`, `.cursor`, `.codex`, `.env` and `.env.*` (not the examples), and the names a host tool runs or reads as code, `setup.py`, `setup.cfg`, `conftest.py`, `sitecustomize.py`, `usercustomize.py`, `pyproject.toml`, `uv.toml`, `uv.lock`, `.python-version`, `tox.ini`, `noxfile.py`, `package.json`, `.npmrc`, `Makefile`, `GNUmakefile`, `justfile`, `.envrc`, `.husky`, `.pre-commit-config.yaml`, `.github`, `.circleci`, `.gitlab-ci.yml`, `.travis.yml`. The removal names what it took, and the model is told why the file is gone. Only names that did not exist before the command are removed: a project's own `pyproject.toml` or `Makefile` stays editable, as before.
- Residual risk of the root rule: inside one command the protected names exist and work, and nothing on the host runs before the check at the command's end. A name that is not on the list, such as a new `Dockerfile`, `.gitignore` or `package-lock.json`, stays. A command can also remove a plain file at the root once `root_create: allow` is on, which strict does not allow. Under bubblewrap alone the root is writable and the check is the only protection for new names. Landlock alone never gets `root_create: allow`: its rule on the root would be inherited by `.git` and `.sophon` too.
- `root_create` (a profile key, default `allow`) lets a `workspace: rw` profile on `backend: auto` or `bwrap` create, read, rewrite and rename plain entries at the workspace root. Landlock grants that right to the root, which every folder below inherits; bubblewrap keeps `.sophon`, `.git` and the code sophon runs from read-only in the mount namespace, so the grant does not reach them. To go back to strict, set `root_create: strict` in the profile. A child profile can narrow to strict, and a strict parent stays strict. Where allow cannot apply, the default does not fail: on Landlock alone (no bubblewrap, or `backend: landlock`) a session runs strict, and the first command's result carries one `harness: new entries at the project root are refused on this route` notice, which the event log keeps as part of the tool result. An explicit `root_create: allow` on such a route is an error, and profile parsing refuses it with `backend: landlock`, `seatbelt` or a read-only workspace. Seatbelt, bubblewrap alone and Windows are unchanged: the setting does nothing there. The strict refusal hint (the harness line that says the sandbox does not allow new root entries) appears only when strict is in effect. Under allow a root write is not refused, so there is no such line. `/eval agent --root-create strict` measures the strict route, and the report records `sandbox.root_create`.
- A child that calls `setsid` leaves the process group and outlives the timeout. It stays confined. On macOS, with no PID namespace and nothing like `--die-with-parent`, it also outlives sophon and a later switch to `read-only`, and keeps the rights it started with.
- On macOS a confined command can create any other new file at the workspace root, `json.py` say. A plain `python -m ...` started there later imports it first; use the console scripts (`sophon-cli`) or `python -P`.
- On macOS a confined command can read the start-up arguments and environment of every process the user runs (`KERN_PROCARGS2`), sophon and the shell that started it included. Seatbelt does not gate it. Tokens exported in the shell are exposed this way. What sophon loads from `.env` is not in sophon's own start-up environment, but it reaches the processes sophon starts (a download child gets `HF_TOKEN` in its environment and arguments), and a confined process that is still running, such as a `setsid` survivor, can read those. Keep tokens in `.env` rather than exporting them, and do not leave confined commands running.
- In a git worktree, a confined command cannot write the git folders outside the workspace, so `git add` and `git commit` fail there as they do below `.git`.
- Submodules and `--separate-git-dir` checkouts have a `.git` file without a back-pointer, so git fails under Landlock there even in `read-only`.
- Git hooks in a tracked folder (`core.hooksPath`, husky's `.husky/`) are writable in `workspace-write` and run at the next host-side `git commit`. Only `.git/hooks` is protected.

vm: KVM works (boot to ssh in 25 s), every shell tool sees the VM's disk, and one reused ssh connection makes a call about 22 ms. `net: none` boots the guest with no route or DNS. `net: full` gives the guest unrestricted egress, the host's loopback services included. The port moves up from 2222 when that is taken. `up` refuses a running VM booted with another network, memory, CPU count or display, and a VM built from another image (`/vm reset` rebuilds it from the profile's image). A broken active profile makes every `/vm` verb refuse instead of using the default VM. No workspace share yet. `shell_exec` is auto-allowed.

## Locks

1. Fail closed. A profile names the guarantees it needs. If no available backend provides them, the call errors with the missing piece and the install hint. Never fall back to `full`.
2. Profiles and bindings are human-written (yaml or slash). No tool can change them. Policy files stay unwritable from inside every backend. `full` has no backend, so a model's shell command there has the policy and hook files put back after it exits (see Limits).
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
    net: none                     # none | full: drop web_search, Gmail, Drive, arXiv, GitHub, Overleaf
    tools: ["shell_*", "editor_read", "vault_*"]   # glob allow-list, empty = all
  scratch:
    backend: vm
    net: none                     # vm: the guest itself is offline
    limits: {mem_mb: 4096, cpus: 4, timeout_s: 120}   # mem_mb, cpus and disk_gb need backend vm
  desk:
    backend: vm
    vm: desk                      # a machine of its own; leave out for the shared default VM
    image: debian                 # ubuntu | debian, for a VM not built yet
    display: true                 # virtual GPU and tablet pointer
    limits: {disk_gb: 30}         # sizes a new disk, grows an existing one, never shrinks it
assign:
  - model: "hf:*"                 # backend:model glob, case-insensitive
    sandbox: reader
    lock: true                    # /sandbox cannot change it while it matches
  - agent: research               # subagent type
    sandbox: read-only
```

Built-in profiles: `full`, `workspace-write`, `read-only`, `vm`. They cannot be redefined. The route is `backend:model`: the server model name, or the preset (else the folder name) for `hf`. `net: engine` is rejected until the engine exists. Under bubblewrap the shell is offline whatever `net` says. Landlock alone (no bubblewrap on the host, or `backend: landlock`) stops TCP but not UDP or local sockets, so `net: none` runs the shell in bubblewrap and refuses where it is missing; `backend: landlock` with `net: none` is rejected. `net: none` also drops the built-in tool packs that reach the network. It does not cover MCP tools: leave them out with `tools:`.

Resolution order: locked binding, `/sandbox NAME` session override, first matching binding (session bindings first, then `harness.local.yaml`, then `harness.yaml`), `sandbox:`. A child takes its parent's active profile as a floor: the stricter mode on the host backend with more layers (Landlock alone < `auto` < `bwrap`), both tool lists, `net: none` if either has it, and the smaller limits. A VM held to a host shell profile, either way round, is offline. A child held to a VM parent runs in the parent's VM, with the parent's image and display; the smaller memory and CPU limits apply at that VM's next boot.

A lock binds what can be changed from chat, not the files: `harness.local.yaml` is human-written and can redefine a locked profile (even as `{backend: full}`) or add a locked binding that matches first. An empty route (no model loaded) matches no binding, not even a locked `*`.

### Tool sets per route

The model is offered one of two tool sets, chosen by its route's context window (`harness/toolset.py`, `tool_sets:` in `harness.yaml`):

- **core**: `shell_ls`, `shell_read`, `shell_cd`, `shell_exec`, `editor_read`, `editor_propose_edit`. A route with a window at or below `small_window` (32768 by default; the chat's window is the loaded model's, or 32k for a local route whose window is unknown) gets this set.
- **full**: every NexusTool, as before. Larger windows and API routes get it, and so does an unknown window.

```yaml
tool_sets:
  small_window: 32768             # tokens; at or below this window the core set is offered
  core: ["lmstudio:*"]            # route globs that always get the core set
  full: ["api:*"]                 # route globs that always get the full set; beats core
  mcp:                            # MCP connectors kept in the schema, per route glob
    "lmstudio:*": [obsidian]      # "*" keeps all; a core route keeps none without a row
```

A profile's `tools:` list is an explicit choice and replaces the default: a route bound to `reader` above offers exactly what `reader` allows, whatever its window. Every offered tool still passes the profile's allow-list and `net` rules. `/tokens` prints the set a route is offered, its schema cost in tokens, and the full set's cost for comparison. Without a window (the default for a caller that passes none), nothing is narrowed.

Not built yet: loading the tools outside the core set on demand (a search tool that returns their schemas, CTX-2 and PROT-4). Until then a small route that needs `vault_*` or `web_search` must be given a `full` or `tools:` row.

```text
/sandbox                     profile, mode, backend, source, route
/sandbox NAME                session override. Refused under a locked binding
/sandbox default             clear the session override
/sandbox list                profiles (active marked, invalid with reason) and bindings
/sandbox assign [ROUTE] NAME session binding, current route when ROUTE is left out
/sandbox persist             write override and session bindings to harness.local.yaml
/sandbox enter [NAME]        human shell mode inside the profile (NAME until leave)
/sandbox leave               back to chat, previous override restored
```

`/sandbox check`, a confinement self-test, is planned for step 10 and does not exist yet.

| Backend | Write confine | Read confine | Policy files | Net | Limits | Needs |
| --- | --- | --- | --- | --- | --- | --- |
| `landlock` | yes | allow-list of roots | per-entry rules, no new top-level entries | TCP ports, not UDP | rlimit | ABI 4+, nothing to install |
| `bwrap` | yes | tmpfs over home | ro-bind | none or host | rlimit, cgroup when a user systemd exists | `bubblewrap` |
| `vm` | own disk | sees only the share | not shared | `restrict=on` plus one forwarded port | hard mem, cpu, disk | QEMU, KVM for speed |
| `full` | none | none | harness rule only | host | timeout | nothing |

Landlock port rules were probed here: connect to the allowed port succeeds, any other TCP connect or bind gets EACCES, UDP still leaves. `net: none` therefore needs a network namespace (bwrap, or `unshare --net`, which works rootless on this kernel).

Windows TUI: confined backends run inside WSL through `SOPHON_WSL_DISTRO`, as they do today. Native Windows confinement is out.

`net: engine` means the one reachable socket is the local model endpoint. landlock: a connect rule for that port. bwrap: `--unshare-net` plus the engine's unix socket bound in. vm: `restrict=on` and a reverse forward over one persistent ssh control connection, which also removes the per-command handshake.

Desktop VM (step D1 of the vault note `Harness/Desktop Sandbox`): a profile can name its own VM (`vm:`), pick `image: debian` (Debian 13, the full "generic" image, whose kernel has the virtio GPU driver), ask for a `display` and set `limits.disk_gb`. Every VM has a QEMU control socket (`qmp.sock`) for screenshots, input and reset from the host. `/vm provision desktop` installs sway, wlroots 0.18 headers and a toolchain, and a `sophon-desktop` service that cannot start at boot. Checked: sway on the virtual display, a host-side screenshot of it, and a reboot from inside after which the ssh control connection came back by itself in about 25 s. VM disks run with `cache=unsafe` (`SOPHON_VM_DISK_CACHE` overrides): synced writes through the WSL disk image were below 1 MB/s. Not built: `net: allowlist`.

Control from outside (steps D2 and D3): `/vm screenshot|type|key|click|reboot` and `/vm snapshot|restore|snapshots|forget`, with `vm_*` tools for the model that exist only in a vm profile and ask before each call. They go through QEMU's control socket (`src/integrations/shell/qmp.py`, run by the VM script), so they work when the guest does not answer. A vm profile's network goes with every verb (`--want-net`): a `net: none` profile does not type into or roll back a VM booted online. Snapshots are internal qcow2 snapshots: with memory when the VM runs, disk only when it is stopped. A name is never reused, so no checkpoint is deleted before its replacement exists. `reboot` and `restore` wait for a new boot to answer ssh; after 90 s without one they return the boot log tail (control characters removed) and a screenshot. Only an image file sophon itself named goes to the model, never a path in the script's output: that output carries the guest's boot log.

## Substeps

1. Done. Landlock correctness. Typed syscall arguments, ABI probe, `no_new_privs`, handled set chosen by ABI (write rights, TRUNCATE, REFER). `read-only` handles write rights. Forked-child tests, skipped when the ABI is 0.
2. Done. Read confinement and policy files under Landlock. Readable-roots allow-list (system dirs, workspace entries). Write rules per top-level workspace entry, skipping `.env`, read-only for `.sophon`, `.git`, `.claude`, `.cursor`, `.codex`. TCP rules from ABI 4, signal scope from ABI 6. Also shipped: bubblewrap hardening (all namespaces, fresh `/dev`, `/proc`, `/tmp`, `/run`, which removes WSL interop), env vars that look like credentials dropped, own session and scratch dir per command, group kill on timeout and on Ctrl-C.
3. Done. Inheritance. `clone_child_session` carries `sandbox` and the override. `SOPHON_WSL_DISTRO` in `sandbox.py`. Test: the child of a `read-only` parent is `read-only`.
4. Done. `SandboxProfile`, yaml parser, built-ins, `choose_layers(backend, host)`. Pure functions. Table tests include the fail-closed rows.
5. Done. Bindings. `assign:` parser, `resolve_profile(route, agent_type, session)`, the `/sandbox` verbs, re-resolve on model switch, HUD `sbx=NAME`. Also `/sandbox default` and the child floor.
6. Done. Executor seam. `SandboxExecutor.run / read_text / list_dir / chdir` with host, landlock, bwrap and vm implementations. All `shell_*` tools go through it. Removes the vm split view and its system-hint caveat. Shipped as command execution through the runner (`integrations/shell/executor.py`) rather than one class per backend, so each backend's guarantees apply unchanged.
7. Done. Tool filter and net policy. `tools:` globs filter the schema and deny at execute. `net: none` drops the network packs (`web_search`, arXiv, GitHub, Google). Reuses `filter_child_tools`.
8. Done, except the share. VM hardening in `sandbox-vm.sh`. `restrict=on`, ssh control connection with the engine reverse forward, workspace share `ro|rw` (9p first, rsync over ssh if the guest kernel lacks it), per-session qcow2 overlay so reset is instant, KVM hint in `/vm status`. Shipped: restrict=on via `net: none`, the ssh control connection (no engine forward until the engine exists), limits, free-port choice, net mismatch refusal. The overlay reset and KVM hint already existed. Deferred: the workspace share. A 9p share would expose `.env` inside the VM, so it needs a copy-in that skips secrets.
9. Partly done. bwrap refresh. Done: tmpfs over home and `/mnt` with tool dirs bound back (closes the Windows TUI read gap in the table). Open: engine unix socket, optional `systemd-run --user --scope` memory cap.
10. Trace and self-test. `sandbox=profile/backend` on `ToolCallTrace`. `/sandbox check` runs the probe set (write outside, truncate outside, read `~/.ssh`, overwrite policy, connect out) and prints pass or fail per guarantee.

Steps 1 to 8 are done, apart from the VM workspace share. Step 6 is the largest and may split in two commits.

## Done when

- `/sandbox check` passes here for `read-only`, `workspace-write` and one vm profile.
- `/model` to a bound route switches the profile and the HUD shows it.
- In a vm profile `shell_ls` and `shell_exec ls` show the same tree.
- A locked binding cannot be loosened from chat. A child cannot run looser than its parent.
- Unit tests cover resolution, fail-closed, inheritance and the Landlock probes.

## Out

- Docker / Podman backend. The CLI is installed, the daemon is not running, and it needs its own spec.
- Host allow-list egress proxy (`net: allowlist`). After step 8.
- Native Windows confinement (restricted tokens, AppContainer).
- Firecracker, VM pools, multi-machine. Tiers 2 and 3 of the vault brainstorm.
- MCP stdio servers inside a profile. Lands with [next-mcp-stdio-scrape.md](next-mcp-stdio-scrape.md).

## Host setup (human, once)

```bash
sudo apt install -y bubblewrap        # done 2026-11-28
sudo modprobe kvm_intel               # done, lost on wsl --shutdown
sudo chmod 666 /dev/kvm               # still needed: the device is root-only
```

To keep KVM across restarts, under `[boot]` in `/etc/wsl.conf` (untested): `command = /bin/sh -c 'modprobe kvm_intel && chmod 666 /dev/kvm'`.

## Relation to vault notes

- `Sophon/Harness/Desktop Sandbox`: design for a VM with a display (screenshots, input, reboot, snapshots, allow-list egress, credential handover). Not scheduled yet. Runnable workflows: [../reference/sandbox-workflows.md](../reference/sandbox-workflows.md).
- `Systems Engineering/Sandboxing`: model server on the host, agent in a box that reaches one port. That is `net: engine`.
- `Sophon/Harness/Sandbox` (agent VM brainstorm): Option C, one VM per session, is the vm backend. Its Tier 1 is steps 6 and 8.
