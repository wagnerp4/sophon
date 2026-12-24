# Conversation compact (`/compact`)

Production harnesses compact the **conversation body** when the window fills. Sophon does not. The window is trailing turns plus a budgeted memory pack plus `/tool-rounds`.

`/memory compact` is a different verb. It folds scratch notes into one episodic row. Do not overload it.

Default: auto-compact **on in local energy**. In API energy it is **off** unless `/compact billed on`, because the summary is another hosted completion.

## What gets compacted

Compacted:

- Older `user` / `assistant` turns in `state.messages`.
- Older tool-result payloads that are already in that list.

Rebuilt every turn, never summarized:

- System prompt, harness hint, skills catalog, memory pack, RAG block.

Those blocks already have char budgets ([memory.md](memory.md), [skills.md](skills.md)). Compacting them would fight those budgets.

Keep a tail of recent turns verbatim (`SOPHON_COMPACT_KEEP_TURNS`, default 6, same order of magnitude as `SOPHON_MEMORY_RECALL_TURNS`).

## Slash surface

```text
/compact              status (on/off, last run, tokens before/after if known)
/compact on           enable auto (default)
/compact off          disable auto. Manual /compact now still works.
/compact now          run once, even if under the threshold
/compact status       same as bare /compact
/compact billed on    allow auto-compact while energy is api (billed)
/compact billed off   API auto-compact stays off (default)
```

`/help generation` (or a `context` section) lists it. Do not put this under `/memory`.

Env:

```powershell
$env:SOPHON_COMPACT="1"
$env:SOPHON_COMPACT_KEEP_TURNS="6"
$env:SOPHON_COMPACT_RATIO="0.70"
```

`SOPHON_COMPACT=0` disables auto at process start. `/compact off` is the session override.

## Trigger

Before assembling the next model request, if auto is on and estimated conversation tokens (messages only, not system blocks) exceed `ratio * context_length`, run compact.

`context_length` comes from the loaded combo (`/setup` ctx, LM Studio reported n_ctx, or API model table). If unknown, fall back to 32k for local and 128k for API.

Do not compact in the middle of an in-flight tool loop. Wait for the turn to settle, then compact before the next user message or before the next parent request after a one-shot subagent returns. The one exception is the in-turn overflow path below, which runs only when a tool loop would otherwise overflow the window.

## In-turn overflow path

A long agent turn can fill the window with its own tool results. Before every model call in the tool loop (the first call, each later round, and the final answer after the round cap), the loop checks the request. The check has three stages, in order, and stops at the first one that brings the request under the limit.

Limit: `context_length` minus the reply reserve (`max_new_tokens`). Size: `chars / 4` over message text and tool-call arguments, plus the tool schemas. Images are not counted.

1. **Trim (CMP-1).** Elide older tool results of the current turn, oldest first. A result over 1,200 characters is cut with the shell's head/tail rule (`truncate_output`, reused): about 300 characters of head, 600 of tail, and a marker between them that says how many characters were cut and to re-run the tool to see them. The latest round's results are never elided. System messages, user and assistant text, and the pinned blocks (system prompt, rules, skills, memory pack, RAG block) are never touched. Event `context.trim`.
2. **Compact.** Still over: summarize the conversation before the current turn into one `Conversation summary (compacted):` note, the same summary as the trigger path, using the same model. Only the current turn stays verbatim on this path (`keep = 1`), because the in-flight turn must not lose its own results. The same prefix is replaced in the session's messages, so the next turn does not summarize it again. Gates are the ones above: local when auto is on; API only after `/compact billed on` and a confirmed estimate, otherwise the path is skipped with a line that says why. A failed summary disables auto for the session, as above. Event `compaction`, parent = turn, `failed` set when the summary was not applied.
3. **Stop (CMP-10).** Still over after 1 and 2, or one item alone (the current user message, or the latest round's result) fills the window. The turn ends with no further model call. Its reply is the overflow message, which names the request size, the window and the reserve, and suggests `/compact now`, `/clear` or a larger window. The message is stored as the assistant turn, so the model reads it next turn. Event `context.overflow`.

Every stage that changes the request emits its event with token counts before and after (see [event-log.md](../reference/event-log.md)). Trim and compaction also print one HUD line each.

Not in scope: a provider's own overflow error (CMP-10's compact-and-retry). The check runs before the call, so the provider should not see an oversize request from this loop.

## Algorithm (v1)

1. Split `state.messages` into `prefix` (older than keep) and `tail` (last `KEEP_TURNS` user/assistant pairs, including their tool messages).
2. If `prefix` is empty, no-op.
3. Summarize `prefix` with the **current** model into one assistant-visible system or `user` summary message labeled `Conversation summary (compacted):`. The summary must list decisions, file paths, and open TODOs. It must not invent tool results.
3a. Pin the user's constraints. Every sentence in the prefix's user messages that states a constraint (a cue such as "don't", "never", "always", "must", "avoid", "make sure") is copied verbatim into a `Pinned constraints (user-stated, verbatim):` section at the end of the note, one quoted line each. The code, not the model, writes that section: constraints from earlier summary notes are carried first, in their stored bytes, and any constraints section the model wrote is dropped. The in-turn path (`turn_compact`) pins the same way. Every request also restates the pinned lines in the last user turn (`Constraints in force`), so the stable prefix stays byte-identical.
4. Replace `prefix` with that one message. Keep `tail`.
5. Append a compact event to the chat log / turn trace: timestamp, n_removed, n_kept, chars before/after.
6. Print a one-line HUD note: `(compacted N turns -> summary)`.

Failure (model error, empty summary): leave messages unchanged, disable auto for the rest of the session, tell the human. Do not retry in a loop.

Local energy: auto-compact on. Same resident weights. HUD `(compacted N turns)`. Not a USD event.

API energy: auto-compact off unless `/compact billed on`. Skip line must say why, with an estimate: `(compact skipped: api, est $0.02 — /compact now or /compact billed on)`. `/compact now` prints the estimate, ask-and-hold, then runs. Ledger row `purpose=compact`. Over cap: skip. Never silent spend. Spec: [energy.md](energy.md).

## Relation to memory

After a successful compact, optional: write the summary into working scratch (`memory_write` path) so `/memory compact` can later promote it. v1 does **not** auto-promote to `facts.md`. Review still owns durable facts.

Do not treat compact as DSH session-log projection. v1 mutates the in-memory message list and writes a trace line. Each compaction is now written to the session event log as a `compaction` event (see [event-log.md](../reference/event-log.md)). TODO: persist compact generations so `/reset` does not revive the unsummarized prefix from SQLite unless we store the summary as the canonical transcript.

## Implementation sketch

- `src/processing/text/context/compact.py` - `should_compact`, `split_prefix_tail`, `apply_summary`.
- Call site: `build_messages_for_model` or the chat turn entry before it, so every backend shares it.
- Token estimate: chars/4 as v1. Replace with tiktoken / Anthropic count when energy already parses usage.
- Tests in `tests/test_context_compact.py` when implementation starts (user asked no new test scripts until then).

## Non-goals

- Compacting skills or memory pack.
- Recursive compact of the summary itself until the tail+summary still exceeds the ratio (one pass per trigger is enough. If still over, drop oldest summary and keep tail).
- Hermes `/compress` trajectory dumps for training.
- Codex internal guardian compact as a hidden subagent.

## References

- [Anthropic, Effective context engineering for AI agents](https://www.anthropic.com/engineering/effective-context-engineering-for-ai-agents)
- [Claude Code compaction (docs)](https://code.claude.com/docs/en/costs)
- [Hermes `/compress`](https://hermes-agent.nousresearch.com/docs/user-guide/cli)
- [DSH session log / deriveMessages](https://github.com/deepseek-ai/deepseek-harness/blob/main/docs/architecture.md)
