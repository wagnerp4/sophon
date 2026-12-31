// The view of one session, built only from the event stream (and the snapshot's facts).
// applyRecord() is pure: it takes a view and one event record and changes the view. Unknown event
// types are ignored, so a newer server does not break this page.

export const WRITE_TOOLS = new Set(["write_file", "editor_propose_edit"]);
export const READ_TOOLS = new Set(["read_file", "editor_read"]);

// Words for the run-end banner: the same vocabulary as the terminal and headless runs.
export const RUN_END = {
  completed: { title: "Done", detail: "The answer is in.", actions: [] },
  unverified: { title: "Finished, not verified", detail: "The model says it is done; the checks disagree.", actions: ["continue"] },
  truncated: { title: "Cut off", detail: "The reply hit the output limit. Nothing is lost on disk.", actions: ["continue"] },
  timeout: { title: "Out of time", detail: "The time budget ran out. Work so far is kept.", actions: ["continue"] },
  "max-rounds": { title: "Out of rounds", detail: "The round limit was reached with no final answer.", actions: ["continue"] },
  cancelled: { title: "Stopped by you", detail: "No file is left half-written.", actions: ["continue"] },
  closed: { title: "Interrupted", detail: "Sophon was closed before this was done.", actions: ["continue"] },
  error: { title: "Error", detail: "The run stopped on an error.", actions: ["continue"] },
  overflow: { title: "Context full", detail: "The conversation no longer fits the model's window.", actions: [] },
  "malformed-call": { title: "Malformed tool call", detail: "The model sent a tool call that could not be read.", actions: ["continue"] },
};

const CUT = /\n\[truncated: \d+ chars omitted\]$/; // how the server ends a text that it cut
const MAX_QUEUED = 100; // calls of one reply that are shown before they start

// Long texts arrive as { text, truncated, chars }, short ones as a string.
export function plainText(value) {
  const text = value && typeof value === "object" ? value.text : value;
  return ["string", "number", "boolean"].includes(typeof text) ? String(text) : "";
}

export function emptyView() {
  return {
    items: [],
    toolByCall: new Map(),
    queued: [],
    approvalById: new Map(),
    innerCalls: new Set(),
    subagentSpans: new Set(),
    running: false,
    stepAt: 0,
    round: 0,
    lastRun: null,
    context: null,
    filled: 0, // tokens of the last request and its reply, as the model server counted them
    usage: null,
    checks: null,
    files: new Map(),
    gap: false,
    seq: 0,
    partial: null, // the reply being written: { span, text, thinking }
  };
}

// What the last message led to: { status, answer, id }. Not every turn has an end of its own: one
// without tools has only its answer, and one that could not start has nothing ("none").
export function turnResult(view) {
  const items = view.items.slice(view.items.findLastIndex((item) => item.kind === "user") + 1);
  const end = items.findLast((item) => item.kind === "end");
  const said = items.findLast((item) => item.kind === "assistant");
  return { status: end?.status || (said ? "completed" : "none"), answer: said?.text || "", id: (end || said)?.id };
}

export function applyRecord(view, record) {
  if (typeof record.seq === "number") {
    if (record.seq <= view.seq) return view; // a stream that reconnected may repeat records
    view.seq = record.seq;
  }
  const data = record.data || {};
  if (isSubagentRecord(view, record)) return applySubagentRecord(view, record, data);
  return applyMainRecord(view, record, data);
}

// A saved chat can be damaged, so only what is a file's name and size is taken.
function fileList(files) {
  const known = (Array.isArray(files) ? files : []).filter((file) => typeof file?.name === "string");
  return known.map((file) => ({ name: file.name, kind: plainText(file.kind), size: Number(file.size) || 0 }));
}

function applyMainRecord(view, record, data) {
  switch (record.type) {
    case "message.user":
      // fixed: its text cannot be edited, because Sophon wrote it or the record holds only a part.
      view.items.push({ kind: "user", id: record.seq, text: plainText(data.text), files: fileList(data.files), fixed: data.written === true || CUT.test(plainText(data.text)) });
      return view;
    case "chat.rewind": {
      // The last message is sent again: it and its answer are no longer part of the chat.
      const from = view.items.findIndex((item) => item.kind === "user" && item.id === data.to);
      if (from >= 0) view.items.length = from;
      view.lastRun = null;
      return view;
    }
    case "turn.start":
      view.running = true;
      view.stepAt = timeOf(record);
      view.round = 0;
      view.usage = null;
      view.lastRun = null;
      return view;
    case "model.request":
      if (data.purpose && data.purpose !== "chat") {
        // The advisor's reply or a compaction summary: not an answer to the user.
        view.innerCalls.add(record.span_id);
        return view;
      }
      view.round += 1;
      view.stepAt = timeOf(record);
      return view;
    case "model.partial":
      view.partial = { span: record.span_id, text: plainText(data.text), thinking: plainText(data.thinking) };
      return view;
    case "tool.partial":
      return applyToolOutput(view, record, data);
    case "model.response": {
      view.partial = null;
      if (view.innerCalls.delete(record.span_id)) return view;
      if (Number(data.prompt_tokens) > 0) view.filled = Number(data.prompt_tokens) + (Number(data.completion_tokens) || 0);
      const text = plainText(data.text);
      if (text.trim()) view.items.push({ kind: "assistant", id: record.seq, text, round: view.round });
      for (let index = 0; index < Math.min(Number(data.tool_calls) || 0, MAX_QUEUED); index += 1) {
        const placeholder = { kind: "tool", id: `${record.seq}-q${index}`, name: "tool call", args: {}, status: "queued" };
        view.queued.push(placeholder);
        view.items.push(placeholder);
      }
      return view;
    }
    case "tool.start":
      return applyToolStart(view, record, data, view.queued.shift());
    case "tool.call":
      // A call that a guard stopped has no tool.start: it takes its placeholder here.
      return applyToolCall(view, record, data, view.toolByCall.has(record.span_id) ? null : view.queued.shift());
    case "approval.request": {
      const item = {
        kind: "approval",
        id: String(data.request_id),
        requestId: String(data.request_id),
        tool: String(data.tool || "tool"),
        summary: String(data.summary || ""),
        cut: data.summary_cut === true,
        reason: String(data.reason || ""),
        risk: String(data.risk || "leaves-sandbox-or-irreversible"),
        undo: String(data.undo || ""),
        cwd: String(data.cwd || ""),
        sandbox: String(data.sandbox_profile || ""),
        persistOffered: data.persist_offered === true,
        state: "pending",
        decision: null,
      };
      for (const call of view.toolByCall.values()) call.waiting = true;
      view.items.push(item);
      view.approvalById.set(item.requestId, item);
      return view;
    }
    case "approval.decision": {
      const item = view.approvalById.get(String(data.request_id));
      if (item) Object.assign(item, { state: "answered", decision: String(data.decision || "") , source: String(data.source || "") });
      // The command starts now, not when the question was asked.
      for (const call of view.toolByCall.values()) Object.assign(call, { waiting: false, startedAt: timeOf(record) });
      return view;
    }
    case "chat.note":
      view.items.push({ kind: "note", id: record.seq, text: plainText(data.text) });
      return view;
    case "run.end":
      view.partial = null;
      // A call the model asked for that never started did not run; the run is over.
      for (const placeholder of view.queued.splice(0)) placeholder.status = "not-run";
      view.lastRun = { status: String(data.status || "completed"), rounds: data.rounds, toolCalls: data.tool_calls, error: data.error || null, seq: record.seq, elapsed: view.usage?.elapsed_s ?? null };
      view.items.push({ kind: "end", id: record.seq, ...view.lastRun });
      return view;
    case "turn.end":
      view.running = false;
      return view;
    case "turn.usage":
      view.usage = data;
      return view;
    case "context.sections":
      view.context = data;
      return view;
    case "completion.check":
      view.checks = data;
      return view;
    default:
      return view;
  }
}

function timeOf(record) {
  return Date.parse(record.ts) || Date.now();
}

// A subagent has turns, model calls and answers of its own. They must not end or answer the turn
// that started it, so only its tool calls are shown.
function isSubagentRecord(view, record) {
  return record.type === "subagent.start" || view.subagentSpans.has(record.parent_span_id);
}

function applySubagentRecord(view, record, data) {
  if (record.type === "subagent.start" || record.type === "turn.start") view.subagentSpans.add(record.span_id);
  else if (record.type.startsWith("approval.")) applyMainRecord(view, record, data); // never hide a question
  else if (record.type === "tool.start") applyToolStart(view, record, data);
  else if (record.type === "tool.partial") applyToolOutput(view, record, data);
  else if (record.type === "tool.call") applyToolCall(view, record, data);
  return view;
}

function applyToolStart(view, record, data, placeholder) {
  const item = placeholder || { kind: "tool" };
  const args = data.arguments && typeof data.arguments === "object" ? data.arguments : {};
  Object.assign(item, { id: record.span_id, name: String(data.name || "tool"), args, status: "running", startedAt: timeOf(record) });
  if (!placeholder) view.items.push(item);
  view.toolByCall.set(record.span_id, item);
  return view;
}

// The end of what a running command has written so far. tool.call brings the whole result.
function applyToolOutput(view, record, data) {
  const item = view.toolByCall.get(record.span_id);
  if (item) item.output = plainText(data.text);
  return view;
}

function applyToolCall(view, record, data, placeholder) {
  let item = view.toolByCall.get(record.span_id) || placeholder;
  if (!item) {
    item = { kind: "tool", args: {} };
    view.items.push(item);
  }
  item.id = record.span_id;
  const status = ["done", "failed", "refused"].includes(data.status) ? data.status : data.ok ? "done" : "failed";
  Object.assign(item, {
    status,
    waiting: false,
    name: String(data.name || item.name || "tool"),
    args: data.arguments && typeof data.arguments === "object" ? data.arguments : item.args,
    latency: typeof data.latency_s === "number" ? data.latency_s : null,
    result: plainText(data.result),
    permission: data.permission || null,
    profile: data.sandbox_profile || null,
  });
  delete item.output;
  if (status === "refused") item.refusal = item.result;
  const path = item.args && typeof item.args.path === "string" ? item.args.path : null;
  if (status === "done" && path && WRITE_TOOLS.has(item.name)) {
    view.files.set(path, { tool: item.name, seq: record.seq });
  }
  view.toolByCall.delete(record.span_id);
  return view;
}

// The approvals still waiting for an answer, oldest first.
export function pendingApprovals(view) {
  return view.items.filter((item) => item.kind === "approval" && item.state === "pending");
}

// Whether a request may offer "always allow": only the in-project, undoable risk level.
export function persistAllowed(item) {
  return !item.cut && item.persistOffered && item.risk === "in-project-undoable";
}
