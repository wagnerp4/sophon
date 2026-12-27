// The view of one session, built only from the event stream (and the snapshot's facts).
// applyRecord() is pure: it takes a view and one event record and changes the view. Unknown event
// types are ignored, so a newer server does not break this page.

export const WRITE_TOOLS = new Set(["write_file", "editor_propose_edit"]);

// Words for the run-end banner: the same vocabulary as the terminal and headless runs.
export const RUN_END = {
  completed: { title: "Done", detail: "The answer is in.", actions: [] },
  unverified: { title: "Finished, not verified", detail: "The model says it is done; the checks disagree.", actions: ["continue"] },
  truncated: { title: "Cut off", detail: "The reply hit the output limit. Nothing is lost on disk.", actions: ["continue"] },
  timeout: { title: "Out of time", detail: "The time budget ran out. Work so far is kept.", actions: ["continue"] },
  "max-rounds": { title: "Out of rounds", detail: "The round limit was reached with no final answer.", actions: ["continue"] },
  cancelled: { title: "Stopped by you", detail: "Nothing half-written is left behind.", actions: ["continue"] },
  error: { title: "Error", detail: "The run stopped on an error.", actions: ["continue"] },
  overflow: { title: "Context full", detail: "The conversation no longer fits the model's window.", actions: [] },
  "malformed-call": { title: "Malformed tool call", detail: "The model sent a tool call that could not be read.", actions: ["continue"] },
};

// Long texts arrive as { text, truncated, chars }, short ones as a string.
export function plainText(value) {
  if (value && typeof value === "object") return String(value.text ?? "");
  return value === null || value === undefined ? "" : String(value);
}

export function emptyView() {
  return {
    items: [],
    toolByCall: new Map(),
    queued: [],
    approvalById: new Map(),
    running: false,
    stepAt: 0,
    round: 0,
    lastRun: null,
    context: null,
    usage: null,
    checks: null,
    files: new Map(),
    gap: false,
    seq: 0,
  };
}

export function applyRecord(view, record) {
  if (typeof record.seq === "number") view.seq = Math.max(view.seq, record.seq);
  const data = record.data || {};
  switch (record.type) {
    case "message.user":
      view.items.push({ kind: "user", id: record.seq, text: plainText(data.text) });
      return view;
    case "turn.start":
      view.running = true;
      view.stepAt = timeOf(record);
      view.round = 0;
      view.usage = null;
      view.lastRun = null;
      return view;
    case "model.request":
      view.round += 1;
      view.stepAt = timeOf(record);
      return view;
    case "model.response": {
      const text = plainText(data.text);
      if (text.trim()) view.items.push({ kind: "assistant", id: record.seq, text, round: view.round });
      for (let index = 0; index < Number(data.tool_calls || 0); index += 1) {
        const placeholder = { kind: "tool", id: `${record.seq}-q${index}`, name: "tool call", args: {}, status: "queued" };
        view.queued.push(placeholder);
        view.items.push(placeholder);
      }
      return view;
    }
    case "tool.start": {
      const name = String(data.name || "tool");
      const args = data.arguments && typeof data.arguments === "object" ? data.arguments : {};
      const placeholder = view.queued.shift();
      const item = placeholder || { kind: "tool", id: record.span_id, name, args, status: "running" };
      Object.assign(item, { id: record.span_id, name, args, status: "running", startedAt: timeOf(record) });
      if (!placeholder) view.items.push(item);
      view.toolByCall.set(record.span_id, item);
      return view;
    }
    case "tool.call":
      return applyToolCall(view, record, data);
    case "approval.request": {
      const item = {
        kind: "approval",
        id: String(data.request_id),
        requestId: String(data.request_id),
        tool: String(data.tool || "tool"),
        summary: String(data.summary || ""),
        reason: String(data.reason || ""),
        risk: String(data.risk || "leaves-sandbox-or-irreversible"),
        undo: String(data.undo || ""),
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

function applyToolCall(view, record, data) {
  let item = view.toolByCall.get(record.span_id);
  if (!item) {
    item = { kind: "tool", id: record.span_id, name: String(data.name || "tool"), args: data.arguments || {} };
    view.items.push(item);
  }
  const status = ["done", "failed", "refused"].includes(data.status) ? data.status : data.ok ? "done" : "failed";
  Object.assign(item, {
    status,
    waiting: false,
    name: String(data.name || item.name),
    args: data.arguments && typeof data.arguments === "object" ? data.arguments : item.args,
    latency: typeof data.latency_s === "number" ? data.latency_s : null,
    result: plainText(data.result),
    permission: data.permission || null,
    profile: data.sandbox_profile || null,
  });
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
  return item.persistOffered && item.risk === "in-project-undoable";
}
