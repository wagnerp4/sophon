// Checks the workspace page's pure modules: the event reducer and the SSE frame parser.
// Run by tests/test_serve_ui_js.py when node is installed. Exits non-zero on the first failure.
import assert from "node:assert/strict";
import { applyRecord, emptyView, pendingApprovals, persistAllowed } from "../../src/cli/serve/static/js/model.js";
import { parseBlocks, parseInline } from "../../src/cli/serve/static/js/markdown.js";
import { visibleItems } from "../../src/cli/serve/static/js/render.js";
import { parseFrame } from "../../src/cli/serve/static/js/api.js";

let seq = 0;
function record(type, data = {}, extra = {}) {
  seq += 1;
  return { seq, type, ts: "2026-12-26T10:00:00.000+00:00", span_id: extra.span_id ?? null, data, ...extra };
}

function run(records) {
  const view = emptyView();
  for (const item of records) applyRecord(view, item);
  return view;
}

// A user message, a model reply asking for two calls, then the two tool events.
{
  const view = run([
    record("message.user", { text: "list files" }),
    record("turn.start"),
    record("model.request", { messages: 1 }),
    record("model.response", { text: "Let me look.", tool_calls: 2 }),
    record("tool.start", { name: "shell_exec", arguments: { command: "ls" } }, { span_id: "a" }),
    record("tool.call", { name: "shell_exec", arguments: { command: "ls" }, status: "done", latency_s: 0.2, result: { text: "a.py\nb.py" } }, { span_id: "a" }),
    record("tool.start", { name: "write_file", arguments: { path: "notes.txt" } }, { span_id: "b" }),
    record("tool.call", { name: "write_file", arguments: { path: "notes.txt" }, status: "refused", result: { text: "refused by the sandbox" } }, { span_id: "b" }),
  ]);
  assert.deepEqual(view.items.map((item) => item.kind), ["user", "assistant", "tool", "tool"]);
  assert.equal(view.items[2].status, "done");
  assert.equal(view.items[2].latency, 0.2);
  assert.equal(view.items[3].status, "refused");
  assert.equal(view.items[3].refusal, "refused by the sandbox");
  assert.equal(view.running, true);
  assert.equal(view.round, 1);
  assert.equal(view.files.size, 0, "a refused write is not a change");
}

// A write that succeeded is listed as a change.
{
  const view = run([
    record("tool.call", { name: "write_file", arguments: { path: "a.md" }, status: "done", result: { text: "wrote" } }, { span_id: "w" }),
  ]);
  assert.deepEqual([...view.files.keys()], ["a.md"]);
}

// A queued call is shown as queued until tool.start arrives, then it becomes running.
{
  const view = run([record("model.response", { text: "", tool_calls: 1 })]);
  assert.equal(view.items[0].status, "queued");
  applyRecord(view, record("tool.start", { name: "read_file", arguments: { path: "x" } }, { span_id: "r" }));
  assert.equal(view.items.length, 1);
  assert.equal(view.items[0].status, "running");
  assert.equal(view.items[0].name, "read_file");
}

// A call the model asked for that never started is "not run" once the run ends.
{
  const view = run([
    record("model.response", { text: "", tool_calls: 2 }),
    record("tool.start", { name: "read_file", arguments: { path: "x" } }, { span_id: "x" }),
    record("run.end", { status: "max-rounds", rounds: 1, tool_calls: 1, error: null }),
  ]);
  assert.deepEqual(view.items.filter((item) => item.kind === "tool").map((item) => item.status), ["running", "not-run"]);
  assert.equal(view.queued.length, 0);
}

// Approvals: pending until decided; "always" only for the in-project undoable risk.
{
  const view = run([
    record("approval.request", { request_id: "apr_1", tool: "shell_exec", summary: "ls", reason: "shell_exec", risk: "leaves-sandbox-or-irreversible", persist_offered: true }),
    record("approval.request", { request_id: "apr_2", tool: "editor_propose_edit", summary: "a.py", risk: "in-project-undoable", undo: "reject in the editor", persist_offered: true }),
  ]);
  const pending = pendingApprovals(view);
  assert.deepEqual(pending.map((item) => item.requestId), ["apr_1", "apr_2"]);
  assert.equal(persistAllowed(pending[0]), false, "no always for leaves-sandbox");
  assert.equal(persistAllowed(pending[1]), true);
  applyRecord(view, record("approval.decision", { request_id: "apr_1", decision: "deny", source: "timeout" }));
  assert.deepEqual(pendingApprovals(view).map((item) => item.requestId), ["apr_2"]);
  assert.equal(view.approvalById.get("apr_1").decision, "deny");
}

// The run end keeps its status; a new turn clears it; unknown types change nothing.
{
  const view = run([
    record("turn.start"),
    record("run.end", { status: "unverified", rounds: 3, tool_calls: 2, error: null }),
    record("turn.end", { outcome: "ok" }),
  ]);
  assert.equal(view.lastRun.status, "unverified");
  assert.equal(view.running, false);
  const before = view.items.length;
  applyRecord(view, record("some.future.event", { anything: true }));
  assert.equal(view.items.length, before);
  applyRecord(view, record("turn.start"));
  assert.equal(view.lastRun, null);
}

// Usage, context and checks are kept as the latest values.
{
  const view = run([
    record("context.sections", { window: 32000, total: 13200, sections: [{ name: "System", tokens: 900 }] }),
    record("turn.usage", { spend_usd: null, elapsed_s: 4.2 }),
    record("completion.check", { outcome: "passed", checks: 1, max_checks: 3 }),
  ]);
  assert.equal(view.context.total, 13200);
  assert.equal(view.usage.elapsed_s, 4.2);
  assert.equal(view.checks.outcome, "passed");
}

// The engine sends a reply as { text, truncated, chars }; the page shows its text.
{
  const view = run([record("model.response", { text: { text: "Hello.", truncated: false, chars: 6 }, tool_calls: 0 })]);
  assert.equal(view.items[0].text, "Hello.");
  const silent = run([record("model.response", { text: { text: "", truncated: false, chars: 0 }, tool_calls: 0 })]);
  assert.equal(silent.items.length, 0, "a reply without text is not a message");
}

// A call that waits for an answer says so, and its clock starts with the answer.
{
  const view = run([
    record("turn.start"),
    record("tool.start", { name: "shell_exec", arguments: { command: "ls" } }, { span_id: "s" }),
    record("approval.request", { request_id: "apr_9", tool: "shell_exec", summary: "ls" }),
  ]);
  const call = view.items[0];
  assert.equal(call.waiting, true);
  assert.deepEqual(visibleItems(view).map((item) => item.kind), ["approval"]);
  assert.equal(visibleItems(view).some((item) => item.kind === "thinking"), false);
  applyRecord(view, record("approval.decision", { request_id: "apr_9", decision: "once" }, { ts: "2026-12-26T10:05:00.000+00:00" }));
  assert.equal(call.waiting, false);
  assert.deepEqual(visibleItems(view).map((item) => item.kind), ["tool"]);
  assert.equal(call.startedAt, Date.parse("2026-12-26T10:05:00.000+00:00"));
}

// The live line shows while the model works, and the end carries the answer it closes.
{
  const view = run([record("message.user", { text: "hi" }), record("turn.start"), record("model.request")]);
  assert.equal(visibleItems(view).at(-1).kind, "thinking");
  for (const item of [record("model.response", { text: "Yes." }), record("run.end", { status: "completed" })]) applyRecord(view, item);
  const end = visibleItems(view).at(-1);
  assert.deepEqual([end.kind, end.answer, end.latest], ["end", "Yes.", true]);
}

// Markdown: the blocks and the inline pieces, and text that only looks like markup.
{
  const kinds = (text) => parseBlocks(text).map((block) => block.type);
  assert.deepEqual(kinds("# T\n\ntext\n- a\n  - b\n\n1. c\n\n> q\n\n---\n```js\n# not a heading\n```"), ["heading", "paragraph", "list", "quote", "rule", "code"]);
  assert.deepEqual(parseBlocks("| a | b |\n|---|---|\n| 1 | 2 |")[0], { type: "table", head: ["a", "b"], rows: [["1", "2"]] });
  assert.deepEqual(parseBlocks("- a:\n  ```py\n  x\n    y\n  ```").at(-1), { type: "code", lang: "py", text: "x\n  y" });
  assert.equal(parseBlocks("```\nnever closed")[0].text, "never closed");
  assert.deepEqual(parseBlocks("- a\n  - b")[0].items.map((item) => item.depth), [0, 1]);
  assert.deepEqual(parseInline("a `x*y*` **b** *c*").map((piece) => piece.type), ["text", "code", "text", "bold", "text", "italic"]);
  assert.deepEqual(parseInline("2 * 3 * 4, snake_case_name").map((piece) => piece.type), ["text"]);
  assert.deepEqual(parseInline("[x](javascript:alert)").map((piece) => piece.type), ["text"]);
  // Whatever a model writes, the parsers finish and keep the words.
  const parts = ["#", "-", "|", "`", "```", "*", "**", ">", "\n", " ", "a", "[", "](", ")", "1.", "---", "https:"];
  let state = 7;
  for (let round = 0; round < 10000; round += 1) {
    let text = "";
    for (let index = 0; index < 24; index += 1) {
      state = (state * 1103515245 + 12345) % 2147483648;
      text += parts[state % parts.length];
    }
    for (const block of parseBlocks(text)) parseInline(block.text ?? "");
  }
}

// SSE frames: comments and empty data are skipped; bad JSON is skipped; fields are read.
{
  assert.equal(parseFrame(": ping"), null);
  assert.equal(parseFrame("event: x\nid: 7"), null);
  assert.equal(parseFrame("event: x\nid: 7\ndata: {not json"), null);
  const frame = parseFrame('id: 12\nevent: tool.start\ndata: {"seq":12,"type":"tool.start"}');
  assert.equal(frame.id, "12");
  assert.equal(frame.event, "tool.start");
  assert.equal(frame.data.seq, 12);
  const gap = parseFrame('event: gap\ndata: {"after":3,"oldest_held":9}');
  assert.equal(gap.event, "gap");
  assert.equal(gap.id, null);
}

console.log("serve ui checks passed");
