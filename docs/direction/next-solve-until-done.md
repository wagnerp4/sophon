# Plan: solve-until-done (no cloud GPU fantasy)

Umbrella: [next-mcp-retrieval-loop.md](next-mcp-retrieval-loop.md). Outer loop context: [orchestrator.md](orchestrator.md). Inner spawn: [subagents.md](subagents.md). Energy: [energy.md](energy.md).

## Goal

A **local + API** outer loop that keeps working a task until an evidence gate says done (or budget / human stop). Not a remote GPU swarm, not bounties, not free-tier marketplace fillers.

## Locks

1. One interactive GPU job remains the law. Extra local children serialize or use leftover-VRAM rules from [subagents.md](subagents.md). API children inherit `/energy api` and the spend ledger.
2. Evidence is external: tests green, files exist, check results the harness writes into `STATE.md` Evidence, harness traces (G15b, RUN-2). The maker model does not pass its own “I am done” claim.
3. Human can always `/stop`, Esc, or decline Review. Background children fail closed on 1/2/3.
4. Round and dollar caps stay real: `/tool-rounds`, `SOPHON_TOOL_MAX_ROUNDS`, energy daily cap + ask-and-hold. “Until done” never means unlimited spend.
5. No pod/cluster ordering. No Kaggle/Colab scheduler. No bounty price → rent GPUs.
6. Package layout stays one `sophon` tree. Working name **one** for loop files is fine. Do not split `src/one` until a migration plan exists.

## Shape

```text
goal (human)
  -> STATE.md (goal, blockers, next, evidence)
  -> maker turn (agent mode, tools, optional subagent)
  -> checker (deterministic or cheap API/local classify)
  -> update STATE.md + traces
  -> repeat until pass | cap | human stop
```

Checker v1 prefers **code**: exit codes, path exists, regex on logs. Model-as-judge is optional and never the only gate for merge/push.

## Substeps

1. **`STATE.md` contract**
   - Path: `.sophon/STATE.md` (session/project) or path from `/loop path`.
   - Sections: Goal, Constraints, Evidence, Blockers, Next, Log (append-only short lines).
   - Machine mirror optional later (SQLite). Human-readable file is enough for v1.
   - Slash: `/loop status` prints Goal / Next / last evidence. `/loop clear` only with confirm.

2. **`/loop` entry**
   - `/loop start [goal text]` writes Goal + Next, switches or reminds agent mode.
   - `/loop once` runs one maker→checker cycle and stops.
   - `/loop until` cycles until pass, round budget, or energy hold.
   - `/loop stop` sets a flag the cycle honors between steps.

3. **Maker**
   - Reuses current agent tool loop. No second harness.
   - May call `subagent` / `subagent_fork` within existing depth/active caps.
   - Does not write Evidence or Log. The harness writes both from check results, so the maker cannot mark its own work done, and no write waits for Review (`.sophon/` is read-only for confined commands). (G15b, RUN-2)

4. **Checker**
   - Config block in `.sophon/loop.yaml` only: list of checks. Not STATE.md frontmatter, which the maker can edit. (G15a, VER-4, RUN-2)
   - Each cycle runs the checks first, before the maker turn, so a stale pass from the last cycle is caught. (G15c, RUN-3)

```yaml
checks:
  - type: path_exists
    path: "src/integrations/mcp/host.py"
  - type: shell
    command: "python -m compileall src/integrations/mcp"
    ask: true
  - type: rag_probe_min_hits
    query: "MCP stdio"
    min_hits: 1
```

   - `shell` checks go through the same `shell_exec` policy (ask by default).
   - Fail → append Blockers + Next. Pass → mark done, stop `/loop until`.

5. **Budgets**
   - Max cycles: `SOPHON_LOOP_MAX_CYCLES` (default small, e.g. 8).
   - Inherit tool-round cap per maker turn.
   - Energy ask-and-hold aborts `/loop until` cleanly and records reason in Log.
   - Stall: stop when the same check fails with the same output for `SOPHON_LOOP_STALL_CYCLES` cycles (default 2). Compare outputs after stripping timestamps, durations and absolute paths; otherwise a check that prints a time never repeats and the stall never fires. (G15d, LOOP-7, VER-9)
   - Wall-clock cap `SOPHON_LOOP_MAX_WALL_S`. Under `/energy local` no dollar cap applies, so this is the only time bound. (G15d, LOOP-7, VER-9)
   - Checkpoint per cycle: a VM snapshot in a vm profile, else a commit on a loop branch. Log records ledger cost per cycle and per passed loop. (G15e, RUN-7, RTE-9)

6. **Observability**
   - Dashboard or chat footer: `Loop: idle|running|held|done` + cycle i/N.
   - Traces keep maker/checker ids. Headless: `sophon-cli loop once` later (same contract). TUI-only is incomplete per VISION.

## Done when

- Human can `/loop start`, `/loop once`, and see STATE.md update.
- A failing check continues. A passing check stops `/loop until`.
- Caps and Esc interrupt without orphan workers.
- No new cloud infra. Works under `/energy local` and `/energy api`.

## Out

- Swarm overlay / N-agent fan-in (orchestrator.md sequence after this)
- Continuable remote agents / shared knowledge layer
- Self-evolving skills promotion inside the loop (needs [self-evolution.md](self-evolution.md) eval gates)
- Unlimited tool policy as the default
- Bounty marketplace UX

## Relation to vault wishlist

Vault “Loop Engineering” and “Bounties” collapse here to: **evidence-gated retry on the machine you already pay for** (local VRAM or API dollars). The rest stays backlog.
