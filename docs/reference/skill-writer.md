# Skill writer: draft, re-test, verify

`/skill draft` lets a strong model write a skill for the local executor, then checks the skill
on the executor before anyone sees it. Nothing is written to a skill folder by the pipeline. An
offered draft goes to Review, like `/skill create` and `/skill import`.

## Run it

Set the writer model, then start the chat with a local executor:

```sh
export SOPHON_SKILL_WRITER=anthropic:claude-sonnet-5-6   # backend:model, required
export SOPHON_SKILL_VERIFIER=openai:gpt-5                # optional, defaults to the writer
```

In the chat, with `/backend lmstudio` or `/backend ollama` and `/model NAME` set:

```text
/skill draft write-two            # task ids, comma-separated, as /eval agent
/skill draft smoke 2              # suite selector, attempts per task
/skill draft kind:bug-fix         # every task of one kind
```

The default is five attempts per task. Output shows each arm's pass rate, tokens and time, the
writer and verifier tokens, and the decision. An offered draft is queued with `/skill` Review
(accept or decline there).

## The steps

1. **Baseline.** The selected tasks run on the executor without a skill, in fresh sessions.
2. **Draft.** The writer gets the task instructions and the failed attempts: stop reason, checker
   output and the transcript tail. It never gets the checker source. Its reply must be one
   `SKILL.md` that the catalog parser accepts. A bad reply stops the run here.
3. **Re-test.** The same tasks and attempts run again with the draft added to the system prompt.
   The only difference between the two arms is that text.
4. **Verify.** A verifier call sees the draft, the task list, the two arms' numbers and the
   failures with the skill. It sees none of the writer's messages. It must reply with
   `{"verdict": "approve" | "reject", ...}`. Anything else is a rejection.
5. **Gate.** The draft is offered only when the verifier approves and either the with-skill arm
   passes **strictly more** attempts than the baseline, or it passes **equally often with fewer
   tokens**. Otherwise it is kept in scratch with the reason.

## Where things go

| Item | Location |
| --- | --- |
| Draft and record | `.sophon/skill-drafts/<name>-<time>-<hash>/SKILL.md` and `draft.json` (gitignored) |
| Run transcripts | `data/exps/agent/<run>/` (same as `/eval agent`) |
| Event log | `skill.draft.start`, `skill.measure` (per arm), `skill.model` (per writer or verifier call), `skill.verify`, `skill.draft.end` |
| Cost ledger | API writer and verifier calls add rows to `data/energy/spend.jsonl` with purpose `skill-writer` or `skill-verifier`, through the same energy caps as the chat |

Local writer or verifier calls add no ledger rows, as for any local chat turn. Their tokens are in
the event log and in `draft.json`.

## Reading the result

`draft.json` holds the paired numbers: `delta` is the with-skill pass rate minus the baseline.
With the default five attempts and a few tasks, one attempt is still a small step, so a gain of one
pass can be noise. The gate needs a strict gain in passes, or a tie with fewer tokens; read the
per-task counts before accepting.

## From the shell

`sophon-cli skill-draft` runs the same pipeline with no chat. It needs `SOPHON_SKILL_WRITER` and
a local executor named by flags. Nothing is queued; the draft stays in scratch, and the chat
command to accept it (`/skill import <folder>/SKILL.md`) is printed.

```sh
sophon-cli skill-draft kind:bug-fix --backend lmstudio --model qwen3-coder --attempts 5
```

## Measuring the effect with `/eval agent`

`/eval agent` does not attach skills. To measure a skill change against the suite, run the draft
pipeline on the same selector and compare its two arms. The `system_extra_sha256` in each
`results.json` names the exact skill text an arm ran with.

## Limits

- The pipeline blocks the chat while it runs, as `/eval agent` does.
- One draft per run. There is no beam search and no retry after a rejection.
- The verifier sees the task instructions and results, not hidden tests. It can be wrong.
- Model-written skills score about the same as no skill on their own (SKL-1). The gate is the
  measured delta plus the isolated verifier. Neither proves the skill generalises beyond the
  selected tasks.

## Files

| Path | Role |
| --- | --- |
| `src/eval/skills/pipeline.py` | Orchestration, gate, scratch record, events |
| `src/eval/skills/writer.py` | Writer prompt and draft parser |
| `src/eval/skills/measure.py` | One arm: suite run with or without the draft |
| `src/eval/skills/verifier.py` | Verifier prompt, verdict parser |
| `src/eval/skills/evidence.py` | Failure evidence for the writer and verifier |
| `src/eval/skills/model_call.py` | `backend:model` refs, one completion through the energy gate |
| `src/eval/skills/selection.py` | `kind:` family selector |
| `src/cli/skill_draft_commands.py` | `/skill draft` |
