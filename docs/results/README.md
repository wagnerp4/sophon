# Results

Recorded outputs of real runs, kept so the numbers can be checked later.

- [First real-model runs: Nemotron 4B](nemotron-4b-first-runs.md): the setup, the agent-eval smoke,
  the 10-task Terminal-Bench smoke, the failure modes, and what is still open.
- [Re-run after the harness fixes, and a Terminus 2 baseline](nemotron-4b-rerun-and-terminus.md): the same model after the fixes in #82 to #85, at 1024 and 2048 output tokens, and Harbor's Terminus 2 on the same 10 tasks.
- [Gemma 12B runs: eval smoke and a 5-task Terminal-Bench](gemma-12b-first-runs.md): a larger local model with longer budgets. Timeouts dominate the Terminal-Bench results.
- [Nemotron 4B baseline](nemotron-4b-baseline.md): all 20 eval tasks at 3 attempts and the 10 Terminal-Bench tasks at 3 attempts, on origin/main, for judging later changes.
- [Nemotron 4B eval on the root-create allow default](nemotron-4b-eval-root-allow.md): the agent eval on origin/main of 2026-12-27 with the write tool off and on, against the baseline, with sandbox refusals and guard firings.
- [Agent eval, smoke set](agent-eval/smoke-nemotron-4b-t0/): `results.json`, one transcript per
  attempt, and the terminal log.
- [Terminal-Bench 2.0, 10 tasks](terminal-bench-2/nemotron-4b-t0-10tasks/): job config, per-trial
  results, Sophon results and event logs.
- [Terminal-Bench 2.0 oracle, same 10 tasks](terminal-bench-2/oracle-10tasks/): the reference
  solutions, to show the grader works.

Paths in these files are written relative to `~`. Each run's configuration is in its own folder.
