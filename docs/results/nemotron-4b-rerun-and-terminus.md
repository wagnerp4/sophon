# Nemotron 4B re-run after the harness fixes, and a Terminus 2 baseline

Re-run of the [first real-model runs](nemotron-4b-first-runs.md) on `origin/main` after #82 to #85
(Python 3.11 for the adapter, length-cut replies continued, text tool calls read on local routes). Then
Harbor's reference agent Terminus 2 on the same model and the same 10 tasks. The model is the same:
Nemotron-3-Nano 4B, Q4_K_M, llama.cpp CUDA server, 32k context, one slot. Temperature 0.

Every run was sequential. Only one model job used the GPU at a time (`docker ps` and
`pgrep -f "harbor run"` were checked before each start). Each run had one attempt, not three: the
3-attempt runs did not fit in the time.

## Agent eval smoke (`eval-agent --tasks smoke --attempts 3`, temperature 0)

| Task | Before (1024, pre-#83) | After, 1024 | After, 2048 |
| --- | --- | --- | --- |
| bugfix-pagination | 3/3 | 1/3 | 3/3 |
| data-count-errors | 0/3 | 0/3 | 0/3 |
| edit-add-changelog-entry | 1/3 | 2/3 | 2/3 |
| read-package-version | 0/3 | 0/3 | 0/3 |
| refactor-vat-constant | 3/3 | 3/3 | 3/3 |
| **Pass** | **7/15 (46.7%)** | **6/15 (40.0%)** | **8/15 (53.3%)** |
| 95% interval | 24.8% to 69.9% | 19.8% to 64.3% | 30.1% to 75.2% |
| Runs ending `truncated` | not a status yet | 4 | 2 |
| Tokens (in + out) | 174,806 | 246,825 | 201,251 |
| Wall time, sum of attempts | 739 s | 1,255 s | 1,075 s |
| Infra errors | 0 | 0 | 0 |
| Tool-call path | not recorded by eval-agent | not recorded | not recorded |

Tool-call path is not logged by `eval-agent`. As a proxy, no transcript in any of the three runs kept
a tool call written as text (`<tool_call` or `<function=` in an assistant reply). With the parser on
for `lmstudio`, a text call is turned into a structured one before the transcript is written.

Pass counts moved by 1 to 2 attempts. With 15 attempts, that is inside the noise. The numbers don't
show a real effect of the 2048 setting on this smoke set.

## Terminal-Bench 2.0, same 10 tasks, 1 attempt

Sophon before is the run on `ed729b4` (the state of the first real-model report). Sophon after is
`origin/main`. Both Sophon runs used the adapter defaults (max rounds 30, timeout 1500 s, 1024 output tokens)
except where noted.

| Harness | Pass | Truncated (status) | Tool calls structured / text | Tokens in / out | Wall time, median / total | Infra errors |
| --- | --- | --- | --- | --- | --- | --- |
| Sophon, before (1024) | 0/9 graded | not a status yet (8 trials ended on a length cut) | not recorded | 195,107 / 14,252 | 80 s / 893 s | 1 (Python 3.10) |
| Sophon, after (1024) | 0/10 | 5 | 42 / 0 | 347,520 / 31,744 | 145 s / 1,945 s | 0 |
| Sophon, after (2048) | 0/10 | 5 | 38 / 0 | 311,896 / 53,947 | 258 s / 2,669 s | 0 |
| Terminus 2 (2048) | 0/10 | 0 (8 hit the 30-turn cap) | not applicable | 1,260,586 / 83,171 | 661 s / 6,371 s | 0 |

Per-task detail (reward; status; rounds or turns; tokens in and out; wall time):

| task | Sophon before (1024) | Sophon after (1024) | Sophon after (2048) | Terminus 2 (2048) |
| --- | --- | --- | --- | --- |
| bn-fit-modify | 0; completed, 1 round; 13,842 / 1,072; 109 s | 0; completed, 4; 69,815 / 2,270; 145 s | 0; completed, 2; 26,706 / 1,668; 133 s | 0; max turns, 30; 251,484 / 15,937; 979 s |
| cobol-modernization | 0; completed, 4; 9,048 / 1,590; 65 s | 0; truncated, 4; 17,128 / 3,638; 126 s | 0; completed, 10; 52,675 / 7,917; 273 s | 0; max turns, 30; 137,639 / 7,586; 449 s |
| financial-document-processor | 0; completed, 8; 114,132 / 1,860; 136 s | 0; completed, 8; 114,132 / 1,860; 141 s | 0; completed, 8; 114,132 / 1,860; 147 s | 0; max turns, 30; 79,967 / 7,467; 905 s |
| gpt2-codegolf | 0; completed, 0; 842 / 1,024; 64 s | 0; completed, 0; 2,757 / 1,658; 88 s | 0; truncated, 1; 11,846 / 7,332; 265 s | 0; finished, 2; 2,650 / 2,281; 112 s |
| largest-eigenval | 0; completed, 2; 3,065 / 1,505; 53 s | 0; truncated, 2; 8,516 / 3,553; 112 s | 0; truncated, 2; 11,588 / 6,625; 225 s | 0; max turns, 30; 86,939 / 5,463; 324 s |
| mteb-retrieve | not graded (infra, Python 3.10) | 0; truncated, 2; 9,003 / 4,156; 629 s | 0; completed, 2; 3,068 / 2,650; 597 s | 0; max turns, 30; 80,351 / 5,980; 1,059 s |
| nginx-request-logging | 0; completed, 7; 45,983 / 2,224; 102 s | 0; truncated, 10; 84,289 / 4,419; 168 s | 0; truncated, 4; 47,112 / 7,329; 260 s | 0; finished, 4; 20,519 / 3,207; 164 s |
| pytorch-model-cli | 0; completed, 1; 1,701 / 1,722; 199 s | 0; completed, 1; 3,647 / 2,697; 227 s | 0; completed, 3; 3,697 / 3,914; 256 s | 0; max turns, 30; 63,262 / 8,286; 627 s |
| sparql-university | 0; completed, 1; 2,050 / 1,593; 83 s | 0; truncated, 1; 7,353 / 3,641; 146 s | 0; truncated, 1; 10,425 / 6,713; 237 s | 0; max turns, 30; 276,032 / 4,890; 695 s |
| tune-mjcf | 0; completed, 2; 4,444 / 1,662; 76 s | 0; completed, 6; 30,880 / 3,852; 163 s | 0; truncated, 5; 30,647 / 7,939; 275 s | 0; max turns, 30; 261,743 / 22,074; 1,056 s |

The verifier is binary, so every row is 0. Some trials still pass tests: `largest-eigenval` passes
20 to 23 of 27 under Sophon, and the Terminus 2 `largest-eigenval` run also passes 21 of 27. The
other passes are in the tables in the job folders.

Terminus 2 and Sophon count differently. A Terminus turn is one model call. A Sophon round is one tool
round, and Sophon also runs a continuation call when a reply is cut. Terminus used 3.6 to 4 times the
input tokens of Sophon in total, mostly from its 30-turn runs.

## Top failure modes now

1. **Reasoning that runs into the cap, and never reaches a tool call.** In both Sophon settings five
   trials end `truncated`: the continuation budget (2 per turn) runs out while the reply is still
   plain reasoning, for example "We need to implement faster than numpy's eig ..." or "Let's create
   content: SPARQL query as above. Use shell_write? There's no shell". The 2048 setting moves the
   cut-off but keeps about the same number of truncated trials (5 in both). Higher output limits
   alone do not fix this.
2. **A malformed text tool call still ends the run.** `financial-document-processor` ends on a
   `stop` reply whose content is a `<tool_call>` block with broken tags. The text parser does not
   read it, so Sophon takes it as the final answer and records `completed` after 8 rounds. The same
   trial in both settings, so it is one case, not a count.
3. **Completion claimed while the verifier still fails.** Several trials end on a summary of work
   that the tests do not accept. `pytorch-model-cli` says "Created the required files in /app" and
   fails 5 to 6 tests. `bn-fit-modify` gives a "Summary of actions performed" and fails 8 or 9 tests
   at 2048. Sophon has no check that the verifier-style tests pass before it ends the run.

## Notes and limits

- The eval `tool_call_path` is not recorded, so the eval table has no structured/text split.
- Terminus 2 ran its LiteLLM client on the host, against `127.0.0.1:18434`. Its task containers
  needed no model network. The overlay used for Sophon was not applied to Terminus.
- Terminus 2 used `max_turns=30` and `llm_call_kwargs={"max_tokens": 2048}`. Sophon used
  `max_rounds=30` and `max_new_tokens=2048` (the 2048 run). The two budgets are not the same
  thing, so compare the results, not the budgets.
- One attempt per task, so a 0 out of 10 says little beyond "none of these were solved". The
  3-attempt runs were not done.
- The "before" Sophon run still has the Python 3.10 issue on `mteb-retrieve`. Its result is an
  infra error, not a model result.

Files: [agent eval, after 1024](agent-eval/smoke-nemotron-4b-after-1024/),
[agent eval, after 2048](agent-eval/smoke-nemotron-4b-after-2048/),
[Sophon, after 1024](terminal-bench-2/nemotron-4b-after-1024-10tasks/),
[Sophon, after 2048](terminal-bench-2/nemotron-4b-after-2048-10tasks/),
[Terminus 2, 2048](terminal-bench-2/terminus2-nemotron-4b-2048-10tasks/). The Terminus 2 trajectory
files are not copied (large); the job folder holds the results and verifier output.
