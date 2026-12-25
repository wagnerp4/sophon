# Nemotron 4B baseline on origin/main

A baseline for judging later Sophon changes: Nemotron-3-Nano 4B, Q4_K_M, on the llama.cpp CUDA
server (32,768 context, one slot, about 35 tok/s), temperature 0, max output 2048 tokens. Sophon at
`0edeaad` for the eval (includes #87, #88, #90, #91, #93, #95, #96) and at `0693777` for the
read-task re-run (adds #97). The eval runs every task in `data/agent_tasks` with 3 attempts each.
Terminal-Bench is the same 10 tasks as the earlier Nemotron runs, 3 attempts each.

Raw files (eval `results.json` and transcripts, Terminal-Bench trial folders) stay on the machine
that ran them.

## Agent eval: all tasks, 3 attempts

- **Pass rate: 30 of 60 attempts (50.0%, 95% interval 37.7% to 62.3%).** Per task, pass@1 passes
  10 of 20 tasks, and pass@3 passes 12 of 20.
- **Read tasks.** All four `read-*` tasks scored 0 of 12 at first, because of a sandbox artifact
  (below). After [#97](https://github.com/wagnerp4/sophon/pull/97) they score 12 of 12 (table at the
  end). Combined: **42 of 60 attempts (70.0%, 95% interval 57.5% to 80.1%)**. Combined pass@1 is
  14 of 20 tasks, and pass@3 is 16 of 20.
- **Stop reasons, first run (60 attempts):** completed 31, truncated 17, max-rounds 10, unverified 2.
  No infra errors. I did not count how many attempts hit the 270 s per-call cap, so that number is
  not in this page.
- **Root-write denials.** On the Linux `workspace-write` sandbox, creating a new file at the
  workspace root is denied. Of the 30 failed attempts, 23 are in the eight tasks I checked, and
  each of those 23 had a denied root write in its transcript. The other seven failures were not
  checked for this. The eight tasks are the four `read-*` tasks, `data-count-errors`,
  `data-csv-totals`, `refactor-split-module`, and `edit-fix-readme-typos`. Fixtures were not changed
  here. The one passing `edit-fix-readme-typos` attempt also had denials, because `sed -i` also
  creates a file in the root.

### Per task, first run

| Task | pass@1 | pass@3 | Passes | Stop reasons | Input tokens | Output tokens | Wall s |
| --- | --- | --- | --- | --- | --- | --- | --- |
| bugfix-mean-empty | 1 | 1 | 3/3 | completed 3 | 25,434 | 1,839 | 59 |
| bugfix-pagination | 1 | 1 | 2/3 | completed 2, max-rounds 1 | 47,800 | 6,174 | 181 |
| bugfix-parse-bool | 1 | 1 | 3/3 | completed 3 | 44,180 | 9,377 | 260 |
| bugfix-slugify | 1 | 1 | 3/3 | completed 3 | 29,766 | 8,949 | 246 |
| data-count-errors | 0 | 0 | 0/3 | max-rounds 1, truncated 2 | 51,253 | 16,073 | 454 |
| data-csv-totals | 0 | 0 | 0/3 | truncated 3 | 58,029 | 21,701 | 633 |
| data-dedupe-emails | 0 | 0 | 0/3 | max-rounds 2, truncated 1 | 44,665 | 12,687 | 352 |
| data-rename-drafts | 1 | 1 | 3/3 | completed 2, unverified 1 | 35,449 | 2,866 | 83 |
| edit-add-changelog-entry | 1 | 1 | 2/3 | completed 2, truncated 1 | 30,888 | 5,447 | 162 |
| edit-config-port | 1 | 1 | 3/3 | completed 3 | 13,791 | 1,860 | 56 |
| edit-fix-readme-typos | 0 | 1 | 1/3 | max-rounds 1, completed 1, truncated 1 | 50,051 | 13,463 | 392 |
| edit-settings-json | 1 | 1 | 3/3 | completed 3 | 13,356 | 1,728 | 49 |
| read-count-todos | 0 | 0 | 0/3 | truncated 3 | 43,673 | 16,930 | 485 |
| read-effective-default | 0 | 0 | 0/3 | completed 3 | 34,131 | 4,763 | 135 |
| read-package-version | 0 | 0 | 0/3 | truncated 3 | 63,174 | 24,596 | 703 |
| read-which-method-raises | 0 | 0 | 0/3 | unverified 1, max-rounds 2 | 42,671 | 5,509 | 157 |
| refactor-rename-function | 0 | 1 | 1/3 | max-rounds 3 | 145,989 | 16,961 | 526 |
| refactor-reuse-helper | 1 | 1 | 3/3 | completed 3 | 31,460 | 3,279 | 96 |
| refactor-split-module | 0 | 0 | 0/3 | truncated 3 | 72,038 | 28,711 | 811 |
| refactor-vat-constant | 1 | 1 | 3/3 | completed 3 | 23,958 | 2,967 | 84 |

### Read tasks after #97

| Task | Passes | Stop reasons | Input tokens | Output tokens | Wall s |
| --- | --- | --- | --- | --- | --- |
| read-count-todos | 3/3 | completed 3 | 22,965 | 2,403 | 71 |
| read-effective-default | 3/3 | completed 3 | 19,881 | 3,315 | 98 |
| read-package-version | 3/3 | completed 3 | 16,464 | 1,809 | 54 |
| read-which-method-raises | 3/3 | completed 3 | 17,223 | 1,899 | 58 |

Totals, first run: 901,756 input and 205,880 output tokens. The run took 98 minutes of wall clock.

## Terminal-Bench 2.0: 10 tasks, 3 attempts

Adapter settings: `max_rounds 30`, `timeout_s 1500`, `max_new_tokens 2048`, 2 CPUs, 4096 MB per
task container, one trial at a time, agent timeout multiplier 2.0, model reachable from the task
network.

- **Pass: 0 of 27 graded trials.** Three trials have no grade (below). Every graded reward is 0.
- **Ungraded, 3 trials.** `mteb-retrieve` (attempt 3) and `sparql-university` (attempt 3) hit
  `AgentSetupTimeoutError` (360 s, the task's setup step did not finish). `pytorch-model-cli`
  (attempt 3) finished the agent run (10 rounds, completed), but the verifier timed out at 900 s,
  so no reward was written. These are infrastructure results, not model results.
- **Duration:** about 2 hours 55 minutes of wall time (16:18 to 19:13), 30 trials.

| Task | Trials: status (rounds) | Notes |
| --- | --- | --- |
| bn-fit-modify | completed ×3 (6) | verifier fails |
| cobol-modernization | unverified ×3 (11) | agent claims done; verifier fails |
| financial-document-processor | unverified ×3 (8) | agent claims done; verifier fails |
| gpt2-codegolf | completed ×3 (5) | verifier fails |
| largest-eigenval | truncated ×3 (2) | cut mid-reasoning |
| mteb-retrieve | completed ×2 (3), setup timeout ×1 | |
| nginx-request-logging | truncated ×3 (7–10) | |
| pytorch-model-cli | completed ×2 (10), verifier timeout ×1 | |
| sparql-university | truncated ×2 (1), setup timeout ×1 | |
| tune-mjcf | completed ×2 (6), truncated ×1 (5) | |

Per-trial tokens for the graded trials are in each trial's `agent/sophon-result.json`. Typical
trial: 10,000 to 150,000 input and 2,000 to 8,000 output tokens, 100 to 350 s wall.

## Top failure modes

1. **Root-write denials** in the agent eval (above), 23 failed attempts in the eight tasks checked.
2. **Truncated replies with no tool call.** The main cause of the `truncated` stops in both suites
   (`largest-eigenval`, `sparql-university`, `nginx-request-logging`, the `data-*` tasks).
3. **Claimed completion that the verifier rejects.** `cobol-modernization` and
   `financial-document-processor` end `unverified`, and `bn-fit-modify` and `gpt2-codegolf` end
   `completed` with reward 0.
4. **Infrastructure, not model:** three setup or verifier timeouts (above).

## Compared with earlier Nemotron runs

- Terminal-Bench, same 10 tasks, earlier runs at 2048 tokens with one attempt: 0 of 10 for
  Sophon and 0 of 10 for Terminus 2 ([re-run page](nemotron-4b-rerun-and-terminus.md)). This run
  is 0 of 27 graded trials at three attempts each.
- Agent eval smoke set (5 tasks), earlier 15-attempt run at 2048 tokens: 8 of 15 passed
  ([re-run page](nemotron-4b-rerun-and-terminus.md)). The same five tasks in this run: 7 of 15 on
  the first run, and 10 of 15 after #97 fixed the read-package-version sandbox artifact.
  Attempts are not the same samples, so treat this as a rough comparison.
