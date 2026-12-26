// Builds the page from a view. Model and tool text is untrusted: it only ever goes in through
// textContent, never as markup, and the markdown subset makes elements rather than HTML.

import { RUN_END, persistAllowed } from "./model.js";

const SHELL_TOOLS = new Set(["shell_exec", "shell"]);

export function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = String(text);
  return node;
}

// The markdown subset: paragraphs, fenced code blocks and `inline code`. Everything else is text.
export function renderText(parent, text) {
  const parts = String(text).split("```");
  parts.forEach((part, index) => {
    if (index % 2 === 1) {
      const body = part.replace(/^[^\n]*\n/, "");
      const pre = el("pre");
      pre.appendChild(el("code", "", body.replace(/\n$/, "")));
      parent.appendChild(pre);
      return;
    }
    for (const paragraph of part.split(/\n{2,}/)) {
      if (paragraph.trim() === "") continue;
      const p = el("p");
      paragraph.split("`").forEach((piece, pieceIndex) => {
        if (piece === "") return;
        p.appendChild(pieceIndex % 2 === 1 ? el("code", "", piece) : document.createTextNode(piece));
      });
      parent.appendChild(p);
    }
  });
}

export function formatSeconds(ms) {
  const seconds = Math.max(0, ms) / 1000;
  if (seconds < 60) return `${seconds.toFixed(1)} s`;
  const minutes = Math.floor(seconds / 60);
  return `${minutes} min ${Math.floor(seconds % 60)} s`;
}

// One line that names what a tool call is about: the command, the path, or the first argument.
export function callDetail(item) {
  const args = item.args || {};
  if (SHELL_TOOLS.has(item.name) && typeof args.command === "string") return args.command;
  if (typeof args.path === "string") return args.path;
  const first = Object.values(args)[0];
  return first === undefined ? "" : String(first).slice(0, 120);
}

const STATE_WORDS = { queued: "queued", running: "running", done: "done", failed: "failed", refused: "refused", "not-run": "not run" };

function toolRow(item, handlers) {
  const running = item.status === "running";
  const commandCard = running && SHELL_TOOLS.has(item.name);
  const row = el("div", `row${commandCard ? " card-running" : ""}`);
  row.dataset.state = item.status;
  const head = el("div", "head");
  head.appendChild(el("span", "name", item.name));
  head.appendChild(el("span", "detail", callDetail(item)));
  const state = el("span", "state");
  if (running) {
    state.appendChild(document.createTextNode("running · "));
    const timer = el("span", "elapsed", "0.0 s");
    timer.dataset.started = String(item.startedAt || Date.now());
    state.appendChild(timer);
  } else if (item.status === "done" && item.latency !== null && item.latency !== undefined) {
    state.textContent = `done · ${formatSeconds(item.latency * 1000)}`;
  } else {
    state.textContent = STATE_WORDS[item.status] || item.status;
  }
  head.appendChild(state);
  row.appendChild(head);
  if (item.status === "refused" && item.refusal) {
    row.appendChild(el("p", "refusal", item.refusal));
  } else if ((item.status === "done" || item.status === "failed") && item.result) {
    row.appendChild(el("pre", "result", tail(item.result, 12)));
  }
  if (commandCard) {
    const actions = el("div", "actions");
    // Stop ends the run before its next step; a command already running is not killed.
    const stop = el("button", "btn", "Stop run");
    stop.type = "button";
    stop.addEventListener("click", () => handlers.stop());
    actions.appendChild(stop);
    row.appendChild(actions);
  }
  return row;
}

function tail(text, lines) {
  const parts = String(text).split("\n");
  return parts.length <= lines ? String(text) : `… ${parts.length - lines} earlier lines\n${parts.slice(-lines).join("\n")}`;
}

function approvalCard(item, handlers) {
  const card = el("div", "approval");
  card.tabIndex = 0;
  card.dataset.state = item.state;
  card.dataset.requestId = item.requestId;
  const shell = SHELL_TOOLS.has(item.tool);
  const answered = item.state === "answered";
  card.setAttribute("aria-label", `Approval for ${item.tool}`);
  card.appendChild(el("h4", "", shell ? "Sophon is asking to run a command" : `Sophon is asking to use ${item.tool}`));
  card.appendChild(el("div", "command", item.summary));
  const inProject = item.risk === "in-project-undoable";
  card.appendChild(el("p", "why", inProject
    ? `Stays inside the project.${item.undo ? ` You can undo it: ${item.undo}.` : ""}`
    : "Leaves the sandbox or cannot be undone. There is no \"always\" choice for this."));
  if (item.reason) card.appendChild(el("p", "why muted", `Why it asked: ${item.reason}`));
  if (answered) {
    card.appendChild(el("p", "why", `Answered: ${item.decision}${item.source ? ` (${item.source})` : ""}`));
    return card;
  }
  const actions = el("div", "actions");
  actions.appendChild(actionButton("Allow once", "1", "primary", () => handlers.answer(item.requestId, "once")));
  if (persistAllowed(item)) {
    actions.appendChild(actionButton("Always this exact command", "2", "", () => handlers.answer(item.requestId, "persist")));
  }
  actions.appendChild(actionButton("Deny", "3", "", () => handlers.answer(item.requestId, "deny")));
  card.appendChild(actions);
  return card;
}

function actionButton(label, key, variant, onClick) {
  const button = el("button", `btn ${variant}`.trim());
  button.type = "button";
  button.appendChild(document.createTextNode(label + " "));
  button.appendChild(el("span", "key", `[${key}]`));
  button.addEventListener("click", onClick);
  return button;
}

// Rebuilds the transcript. The focused approval keeps focus across the rebuild.
export function renderTranscript(container, view, handlers) {
  const focused = document.activeElement && document.activeElement.closest
    ? document.activeElement.closest(".approval")
    : null;
  const focusedId = focused ? focused.dataset.requestId : null;
  const scrollNearEnd = container.scrollHeight - container.scrollTop - container.clientHeight < 80;
  const fragment = document.createDocumentFragment();
  for (const item of view.items) {
    fragment.appendChild(itemNode(item, handlers));
  }
  container.replaceChildren(fragment);
  if (focusedId) {
    const again = container.querySelector(`.approval[data-request-id="${CSS.escape(focusedId)}"]`);
    if (again) again.focus({ preventScroll: true });
  }
  if (scrollNearEnd) container.scrollTop = container.scrollHeight;
}

function itemNode(item, handlers) {
  if (item.kind === "user" || item.kind === "assistant") {
    const wrap = el("div", `msg ${item.kind}`);
    wrap.appendChild(el("span", "speaker", item.kind === "user" ? "You" : "Sophon"));
    const body = el("div", "body");
    renderText(body, item.text);
    wrap.appendChild(body);
    return wrap;
  }
  if (item.kind === "tool") return toolRow(item, handlers);
  if (item.kind === "approval") return approvalCard(item, handlers);
  if (item.kind === "note") return el("p", "muted", item.text);
  return el("div", "row muted", item.status ? `${RUN_END[item.status]?.title || item.status}` : "run ended");
}

// Shows the latest run end, with the actions its status offers.
export function renderBanner(banner, view, handlers) {
  banner.replaceChildren();
  const last = view.lastRun;
  if (!last || view.running) {
    banner.hidden = true;
    return;
  }
  const word = RUN_END[last.status] || { title: last.status, detail: "", actions: [] };
  const box = el("div", "end-banner");
  box.appendChild(el("strong", "", word.title));
  const detail = last.error ? `${word.detail} ${last.error}` : word.detail;
  box.appendChild(el("span", "sub", detail));
  const actions = el("div", "actions");
  if (word.actions.includes("continue")) {
    const again = el("button", "btn", "Continue");
    again.type = "button";
    again.addEventListener("click", () => handlers.continue());
    actions.appendChild(again);
  }
  box.appendChild(actions);
  banner.appendChild(box);
  banner.hidden = false;
}

const TERMINAL_CLASS = { user: "t-user", assistant: "t-user", tool: "t-run", approval: "t-attn", note: "t-note", end: "t-muted" };

// The same session as monospace lines: one line per item, the same words as the workspace view.
export function renderTerminal(container, view) {
  const fragment = document.createDocumentFragment();
  for (const item of view.items) {
    for (const line of terminalLines(item)) {
      const node = el("div", TERMINAL_CLASS[item.kind] || "t-muted", line);
      fragment.appendChild(node);
    }
  }
  container.replaceChildren(fragment);
  container.scrollTop = container.scrollHeight;
}

function terminalLines(item) {
  switch (item.kind) {
    case "user":
      return item.text.split("\n").map((line, index) => (index === 0 ? `> ${line}` : `  ${line}`));
    case "assistant":
      return item.text.split("\n").map((line) => `  ${line}`);
    case "tool": {
      const mark = { queued: "·", running: "●", done: "✓", failed: "✗", refused: "!", "not-run": "–" }[item.status] || "·";
      const lines = [`${mark} ${item.name}  ${callDetail(item)}  ${STATE_WORDS[item.status] || ""}`.trimEnd()];
      if (item.status === "refused" && item.refusal) lines.push(`  ${item.refusal}`);
      return lines;
    }
    case "approval": {
      const head = `? allow ${item.tool}  ${item.summary}`;
      if (item.state === "answered") return [`${head}  → ${item.decision}`];
      const keys = persistAllowed(item) ? "[1] once  [2] always  [3] no" : "[1] once  [3] no";
      return [head, `  ${keys}`];
    }
    case "note":
      return [`· ${item.text}`];
    case "end": {
      const word = RUN_END[item.status];
      return [`■ ${word ? word.title.toLowerCase() : item.status}${item.error ? `  ${item.error}` : ""}`];
    }
    default:
      return [];
  }
}

// Updates every running timer. Called once a second; cheap because it only changes text.
export function tickTimers(root, now = Date.now()) {
  for (const timer of root.querySelectorAll("[data-started]")) {
    timer.textContent = formatSeconds(now - Number(timer.dataset.started));
  }
}
