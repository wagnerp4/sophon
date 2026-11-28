# Plan: sandbox assignment and an own local engine

Subplans: [sandbox.md](sandbox.md), [engine.md](engine.md). Policy: [harness.md](harness.md). Children: [subagents.md](subagents.md). Regime: [energy.md](energy.md).

## Goal

1. Bind a local model to a sandbox, so that what the model may touch is a property of the model route and not a flag someone remembers to set.
2. Own the local inference path on Hugging Face weights alone, so Ollama and LM Studio become optional.

Both come from the same sentence in [VISION.md](../VISION.md): the harness bounds what models may do. A model that runs in someone else's daemon and acts in the user's shell is bounded by neither.

## State on 2026-11-28

Shipped, from the docs and the tree: Click CLI and Textual TUI (dashboard, editor, chat). Six chat backends. Policy yaml with allow / ask / deny and plan / chat / agent. Spawn and fork subagents. Skills catalog. Five-tier memory. Energy regime with a spend ledger. Compact. MCP inventory without a stdio client. `/sandbox` with four modes and a QEMU VM. 40 unit tests pass.

Found while preparing this plan. Each item was reproduced, not inferred.

| Area | Finding |
| --- | --- |
| WSL checkout | `.venv` is broken. `pyvenv.cfg` was rewritten to system Python 3.11 on 2026-10-04 while the packages sit under `python3.10`. `sophon-cli` and the tests cannot start from WSL. The tests pass on uv's CPython 3.10 against the same site-packages. |
| Sandbox | Only `full` and `vm` worked. Landlock was dead code behind a ctypes bug, bubblewrap was missing, and its arguments let a command start Windows programs and create policy files. Fixed in sandbox steps 1 to 3, see [sandbox.md](sandbox.md). |
| Sandbox | A subagent child dropped the parent's sandbox. Fixed. |
| VM | Runs without KVM, has open egress, sees no workspace, and only `shell_exec` goes there. |
| Local models | Ollama is installed with no models. LM Studio (three GGUF files) is the working local path. The HF path is in-process, blocking, uncached. |
| HF weights | Llama-2 7B is the only Hugging Face LLM checkpoint on disk. Its template rejects the context builder's multi-system layout and ignores `tools=`. |
| Numbers | tok/s in `/setup` and [subagents.md](subagents.md) is a formula. Measured on the 7B: 16.5 tok/s on today's 4-bit path, 43.0 at fp16. Table in [engine.md](engine.md). |
| Prompt layout | Volatile blocks sit ahead of the conversation, so a prefix cache misses on every turn on every backend. |
| Disk | The WSL image is on `D:` and read 51 MB/s. `/mnt/c` read 195 MB/s. A 7B checkpoint took over four minutes to load. |

The backlog in [TODO.md](../TODO.md) (stdio MCP, retrieval ignore and tags, solve-until-done) is unchanged by this plan. Sandbox steps 1 to 3 are fixes and should go first regardless.

## Locks

1. Same rules as the subplans: fail closed, human-written policy, measure before and after, one commit of about 150 changed lines per step with its test.
2. Nothing here removes a backend. Ollama and LM Studio stay selectable.
3. One interactive GPU job remains the law. The engine is that job, not a second one.
4. No new daemon or container runtime as a hidden dependency.

## Order

```text
0  host      repair WSL venv, chmod /dev/kvm                             (human; bubblewrap and modprobe done)
1  sandbox   steps 1-3   Landlock fix, read confinement, child inherits   (done)
2  sandbox   steps 4-5   profiles and bindings                            (the assignment)
3  engine    steps 1-2   bench, prompt layout                             (useful on LM Studio today)
4  engine    step 3      4-bit decode track                               (the risk, runs alongside)
5  sandbox   steps 6-8   executor seam, tool filter, VM hardening
6  engine    steps 4-6   core, server, client with streaming
7  engine    steps 7-9   tool decoding, fast load, engine sandbox
8  both      sandbox 9-10, engine 10-12
```

Rows 1 and 2 deliver "assign my local LLM to a sandbox" on the current backends. Row 3 is independent of the sandbox work and can run in parallel. Row 4 answers whether the engine can replace LM Studio or only sit beside it, so it should not wait for the plumbing. Row 6 is where a second process appears. Engine step 9 is where the two plans meet: the model runtime itself runs inside a profile.

## Decisions for the human

Defaults are what the subplans assume. Changing one changes the named steps only.

| Decision | Default | Alternative |
| --- | --- | --- |
| What a binding confines | The model's actions (tool world). Runtime confinement arrives with the engine server | Runtime first: needs engine steps 3 and 4 before any sandbox benefit |
| Binding key | Model route `backend:model`, then agent type | Per backend only. Simpler, coarser |
| Locked bindings | Supported (`lock: true`) | Leave out. Any `/sandbox` typed in chat wins |
| Engine host | WSL. GPU, triton and Landlock are all there. Weights then sit on `C:` and load through `/mnt/c` | Native Windows. Fast disk directly, same code, no compile, no engine sandbox |
| Reference model | `gemma4_12b_it`. It is the interactive parent. The GGUF is in LM Studio, the safetensors still need a download | `Qwen3.8-27B`. Harder 4-bit case, tighter VRAM |
| If the 4-bit gate fails | Engine serves what fits at fp16 or 8-bit, LM Studio keeps the large models | Invest in own kernels. Open-ended |
| Docker | Out | Add as a fourth backend after sandbox step 6, with its own spec |

## Done when

- A model route in `harness.yaml` decides the sandbox, the HUD shows it, and `/sandbox check` proves it.
- `sophon-benchmark perf` produces the same table for LM Studio and the engine on the reference model.
- The TUI can chat and run a tool loop against `sophon-engine` with streaming and Esc.
- The gate in [engine.md](engine.md) step 12 has a recorded result, pass or fail.

## Out

- Swarms, bounties, remote GPU. Still [next-solve-until-done.md](next-solve-until-done.md) territory.
- Tool offloading for the 36-tool schema. Related to the prefix work, separate plan.
- Splitting `chat.py` (6,253 lines). Steps here add modules and keep the edits in `chat.py` to call sites.
- CI for the unit tests. Worth a small workflow, not part of this plan.

## Relation to vault notes

- `Engineering/Software Engineering/Systems Engineering/Sandboxing`: its split (model server on the host, agent in a locked box) is the structure of both subplans.
- `Projects/Selfmade/Sophon/Harness/Sandbox`: the agent-VM brainstorm. Its hybrid of options A and C is the vm backend. Firecracker and pools stay out.
- `Projects/Selfmade/Sophon/Harness/Efficiency`: its cache-layout section is engine step 2. Its "measure first" rule is engine step 1.
- `Projects/Selfmade/Sophon/About` ("Agent Virtualization", "2 model trees"): covered by the bindings and by the engine as the local chat tree.
