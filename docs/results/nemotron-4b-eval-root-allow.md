# Nemotron 4B eval with the root-create allow default

A measurement of the agent eval on `origin/main` as of 2026-12-27, with the same model and settings as the
[baseline](nemotron-4b-baseline.md). It runs two arms on one commit, `f2521b3`: the write tool off,
then on. The commit includes the root-create allow default (#104), the sandbox root guard (#99,
#100), the refusal line and per-path guard (#101, #102), the write tip (#103), and the `write_file`
tool (#105 to #108). No code changed for this page.

Setup: Nemotron-3-Nano 4B, Q4_K_M, the llama.cpp CUDA server (container `sophon-llama`, host port
18434, 32,768 context, one slot), temperature 0, top-p 1.0, max output 2,048 tokens. `/eval agent`
ran all 20 tasks in `data/agent_tasks` with 3 attempts each.

## Results

- **Write tool off: 50 of 60 attempts (83.3%, 95% interval 72.0% to 90.7%).** One attempt ended with
  a server error, which the eval counts as infrastructure. The pass rate includes it as a failure.
  Pass@1 is 17 of 20 tasks, and pass@3 is 17 of 20.
- **Write tool on: 57 of 60 attempts (95.0%, 95% interval 86.3% to 98.3%).** No infrastructure
  errors. Pass@1 is 19 of 20 tasks, and pass@3 is 19 of 20.
- **Baseline, for comparison:** 30 of 60 on the first run (50.0%, 37.7% to 62.3%), and 42 of 60
  with the read-task fix in #97 (70.0%, 57.5% to 80.1%).

### Against the baseline

- **Write tool off (83.3%) against the 42/60 baseline (70.0%): inside the noise.** The intervals
  overlap (72.0% to 80.1%).
- **Write tool on (95.0%) against the 42/60 baseline: the intervals do not overlap** (86.3% is
  above 80.1%). This is the only comparison here that is outside the interval overlap. The baseline
  was taken before the root-create allow default and the `write_file` tool, so this is a change in
  harness state, not a controlled test of one change.
- **Write tool on against off: inside the noise.** The intervals overlap (86.3% to 90.7%). The net
  gain is 7 attempts, from 50 to 57.

### Caveat on the intervals

At temperature 0 the three attempts of a task are close to identical. Many tasks repeat the same
stop reason, round count and token count in all three attempts. So the 60 attempts are nearer 20
independent samples than 60, and the intervals above are too narrow. The
pass@1 and pass@3 figures in the list above are the better guide to the task-level picture.

## Per task

Passes are out of 3 attempts. "Tokens" are input and output totals for all three attempts of the
arm, and "wall" is the sum of attempt times.

| Task | Write off | Write on | Write on stop reasons | Write on tokens (in / out) | Write on wall s |
| --- | --- | --- | --- | --- | --- |
| bugfix-mean-empty | 0 | 3 | completed 3 | 26,223 / 1,575 | 53 |
| bugfix-pagination | 3 | 3 | completed 3 | 46,077 / 3,993 | 121 |
| bugfix-parse-bool | 3 | 3 | unverified 3 | 29,241 / 2,469 | 81 |
| bugfix-slugify | 3 | 3 | completed 3 | 36,939 / 3,996 | 124 |
| data-count-errors | 3 | 3 | completed 3 | 19,845 / 4,140 | 123 |
| data-csv-totals | 3 | 3 | completed 3 | 23,101 / 3,248 | 99 |
| data-dedupe-emails | 3 | 3 | completed 3 | 25,359 / 2,577 | 82 |
| data-rename-drafts | 3 | 0 | completed 2, unverified 1 | 56,162 / 4,612 | 145 |
| edit-add-changelog-entry | 3 | 3 | completed 3 | 17,355 / 1,476 | 49 |
| edit-config-port | 3 | 3 | completed 3 | 17,457 / 1,464 | 46 |
| edit-fix-readme-typos | 3 | 3 | completed 3 | 22,269 / 2,169 | 68 |
| edit-settings-json | 3 | 3 | completed 3 | 17,109 / 4,755 | 140 |
| read-count-todos | 3 | 3 | completed 3 | 28,644 / 2,319 | 72 |
| read-effective-default | 3 | 3 | completed 3 | 24,825 / 4,347 | 133 |
| read-package-version | 3 | 3 | completed 3 | 16,986 / 4,386 | 130 |
| read-which-method-raises | 3 | 3 | completed 3 | 17,562 / 1,404 | 48 |
| refactor-rename-function | 2 | 3 | completed 3 | 52,527 / 3,276 | 109 |
| refactor-reuse-helper | 0 | 3 | completed 3 | 46,623 / 3,414 | 107 |
| refactor-split-module | 0 | 3 | completed 3 | 71,283 / 6,846 | 214 |
| refactor-vat-constant | 3 | 3 | completed 3 | 19,428 / 3,648 | 118 |
| **Total** | **50** | **57** | | **615,015 / 66,114** | **2,063** |

Write off, same columns: 669,453 input and 111,824 output tokens, 3,345 s of attempt time. Write
off stop reasons: completed 46, truncated 6, max-rounds 3, unverified 4, error 1 (the server error).
Write on stop reasons: completed 56, unverified 4.

Changes from write off to write on: `bugfix-mean-empty` +3, `refactor-reuse-helper` +3,
`refactor-split-module` +3, `refactor-rename-function` +1, and `data-rename-drafts` -3. Three
attempts at temperature 0 are nearly one sample, so a swing of 3 on one task does not show a cause.
`data-rename-drafts` is the one task that got worse with the write tool on, and it failed all three
times. It should be looked at before the write tool becomes the default.

## Sandbox refusals, guard firings and write errors

| Measure | Write off | Write on |
| --- | --- | --- |
| Sandbox refusals (`not a directory the sandbox can enter`) | 3, all in `bugfix-pagination` | 0 |
| Refusal guard fired (`was refused by the sandbox N times`) | 0 | 0 |
| Repeated-call guard fired (`was called N times in a row`) | 12 (`shell_ls` 5, `shell_read` 5, `shell_cd` 1, `shell_exec` 1) | 0 |
| Log lines: sandbox removed a `.sophon` the model created at the root | 13 | 0 |
| `echo` or `printf` writes that gave a SyntaxError | 0 | 0 |
| Model calls that wrote with `echo` or `printf` redirection | 3 (pattern match, approximate) | 0 |
| `write_file` calls | not offered | 72 |
| Command timeouts | 0 | 0 |

The three refusals are a different kind from the baseline's root-write denials. The shell could
not enter a path that the sandbox hides (`not a directory the sandbox can enter`). All three came
from `bugfix-pagination`. The 13 root-removal lines are the sandbox clearing a `.sophon` folder that
the model created at the project root. The log does not tie each line to a task, so the page does
not assign them to tasks.

The refusal guard from #102 did not fire in either arm.

No attempt ended on a timeout stop reason. The `truncated` stops in the write-off arm are replies
cut off before a tool call, as in the baseline.

## Infrastructure

One attempt in the write-off arm, `refactor-rename-function` attempt 3, ended with the server
error `empty assistant message (finish_reason='stop'; no content/tool_calls)` after 85 s. The
eval marks it infrastructure, so the run exited with code 3 and reported that the pass rate is not
a model result. I did not rerun that arm to replace the attempt. The write-on arm had no
infrastructure errors.

Three earlier attempts were discarded and are not reported. Two runs, one per arm, were stopped at
the owner's request while a separate heavy job ran on the same machine. One more write-off attempt
was aborted by the load watchdog when that job started again. Each arm then restarted from the
beginning. The start and end loads recorded for the two reported arms were between 0.80 and 3.04 (1
minute).

## Setup record

| Arm | Start (UTC) | End (UTC) | Load at start (1, 5, 15 min) | Load at end (1, 5, 15 min) |
| --- | --- | --- | --- | --- |
| Write off | 2026-12-27 03:16 | 2026-12-27 04:13 | 0.80, 0.97, 2.58 | 2.18, 2.01, 1.84 |
| Write on | 2026-12-27 04:22 | 2026-12-27 04:58 | 2.06, 2.70, 2.23 | 3.04, 3.99, 4.48 |

Both arms used `sophon_commit` `f2521b3` and the workspace-write sandbox with `root_create: allow`.
The write-on arm's report records `write_tool` enabled with a 262,144-byte limit. The write-off
arm's report records `write_tool` disabled. The container was stopped after each arm.

Raw files (`results.json` and per-attempt transcripts) stay on the machine that ran them.

## Open questions

- Terminal-Bench was not run, as the brief asked.
- Nothing here checks the root-create default in isolation. The baseline and these runs differ in
  harness state, not in one switch.
- The baseline and these runs differ in harness state (the root-create default and the
  `write_file` tool), so the comparison against the baseline is not a controlled test.
- At temperature 0 the attempts are close to identical, so the intervals understate uncertainty
  (see the caveat above). Repeated runs at a non-zero temperature would give a better estimate.
