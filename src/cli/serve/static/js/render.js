// Builds the page from a view. Model and tool text is untrusted: it only ever goes in through
// textContent, never as markup, and markdown becomes elements rather than HTML.

import { parseBlocks, parseInline } from "./markdown.js";
import { RUN_END, pendingApprovals, persistAllowed } from "./model.js";

const SHELL_TOOLS = new Set(["shell_exec", "shell"]);
const RESULT_LINES = 200;

// What a tool call reads like: [while it runs, once it ran, when it did not run].
const VERBS = {
  shell_exec: ["Running", "Ran", "Run"],
  shell: ["Running", "Ran", "Run"],
  shell_cd: ["Changing folder to", "Changed folder to", "Change folder to"],
  editor_read: ["Reading", "Read", "Read"],
  read_file: ["Reading", "Read", "Read"],
  write_file: ["Writing", "Wrote", "Write"],
  editor_propose_edit: ["Preparing an edit of", "Proposed an edit of", "Propose an edit of"],
};
const VERB_FORM = { running: 0, done: 1, failed: 1 };

export function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = String(text);
  return node;
}

function icon(name) {
  return document.getElementById(`icon-${name}`).content.cloneNode(true);
}

function button(className, label, onClick) {
  const node = el("button", className, label);
  node.type = "button";
  node.addEventListener("click", onClick);
  return node;
}

// ---- Markdown ----

function renderInline(parent, text) {
  for (const piece of parseInline(text)) {
    if (piece.type === "text") {
      parent.appendChild(document.createTextNode(piece.text));
    } else if (piece.type === "code") {
      parent.appendChild(el("code", "", piece.text));
    } else if (piece.type === "link") {
      const link = el("a", "", piece.text);
      // Opens in the system browser. The title shows where it goes, whatever its text says.
      link.href = piece.href;
      link.title = piece.href;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      parent.appendChild(link);
    } else {
      const node = el(piece.type === "bold" ? "strong" : "em");
      renderInline(node, piece.text);
      parent.appendChild(node);
    }
  }
}

export function renderText(parent, text) {
  for (const block of parseBlocks(text)) parent.appendChild(blockNode(block));
}

function blockNode(block) {
  switch (block.type) {
    case "code":
      return codeNode(block);
    case "rule":
      return el("hr");
    case "heading":
      return inlineNode(`h${Math.min(6, block.level + 2)}`, block.text);
    case "quote": {
      const quote = el("blockquote");
      renderText(quote, block.text);
      return quote;
    }
    case "list": {
      const list = el("ul", "list");
      for (const item of block.items) {
        const row = el("li");
        row.dataset.depth = String(item.depth);
        row.appendChild(el("span", "marker", /\d/.test(item.marker) ? item.marker : "•"));
        row.appendChild(inlineNode("span", item.text));
        list.appendChild(row);
      }
      return list;
    }
    case "table": {
      const wrap = el("div", "table-wrap");
      const table = el("table");
      table.appendChild(rowNode(block.head, "th"));
      for (const row of block.rows) table.appendChild(rowNode(row, "td"));
      wrap.appendChild(table);
      return wrap;
    }
    default:
      return inlineNode("p", block.text);
  }
}

function inlineNode(tag, text) {
  const node = el(tag);
  renderInline(node, text);
  return node;
}

function rowNode(cells, tag) {
  const row = el("tr");
  for (const cell of cells) row.appendChild(inlineNode(tag, cell));
  return row;
}

function codeNode(block) {
  const box = el("div", "code-block");
  const head = el("div", "code-head");
  head.appendChild(el("span", "", block.lang || "text"));
  head.appendChild(copyButton(() => block.text));
  const pre = el("pre");
  pre.appendChild(el("code", "", block.text));
  box.append(head, pre);
  return box;
}

function copyButton(read) {
  const node = button("link-button", "Copy", async () => {
    try {
      await navigator.clipboard.writeText(read());
      node.textContent = "Copied";
    } catch {
      node.textContent = "Copy failed"; // the page has no clipboard access here
    }
    setTimeout(() => {
      node.textContent = "Copy";
    }, 1500);
  });
  return node;
}

// ---- Transcript ----

export function formatSeconds(ms) {
  const seconds = Math.max(0, ms) / 1000;
  if (seconds < 10) return `${seconds.toFixed(1)} s`;
  if (seconds < 60) return `${Math.floor(seconds)} s`;
  return `${Math.floor(seconds / 60)} min ${Math.floor(seconds % 60)} s`;
}

// One line that names what a tool call is about: the command, the path, or the first argument.
export function callDetail(item) {
  const args = item.args || {};
  if (SHELL_TOOLS.has(item.name) && typeof args.command === "string") return args.command;
  if (typeof args.path === "string") return args.path;
  const first = Object.values(args)[0];
  if (first === undefined) return "";
  return (typeof first === "object" ? JSON.stringify(first) : String(first)).slice(0, 120);
}

function verb(item) {
  const known = VERBS[item.name];
  if (known) return known[VERB_FORM[item.status] ?? 2];
  return item.name.replaceAll("_", " ");
}

function timer(startedAt) {
  const node = el("span", "elapsed", formatSeconds(Date.now() - startedAt));
  node.dataset.started = String(startedAt);
  return node;
}

function toolState(item) {
  const state = el("span", "state");
  if (item.status === "running") state.appendChild(timer(item.startedAt || Date.now()));
  else if (item.status === "done") state.textContent = item.latency >= 1 ? formatSeconds(item.latency * 1000) : "";
  else state.textContent = item.status === "not-run" ? "not run" : item.status;
  return state;
}

function toolNode(item) {
  const output = item.status === "refused" ? item.refusal : item.result;
  const node = el(output ? "details" : "div", "tool");
  node.dataset.state = item.status;
  const head = el(output ? "summary" : "div", "tool-head");
  head.appendChild(icon("chevron"));
  head.appendChild(el("span", "verb", verb(item)));
  head.appendChild(el("code", "detail", callDetail(item)));
  head.appendChild(toolState(item));
  node.appendChild(head);
  if (output) node.appendChild(el("pre", "result", tail(output, RESULT_LINES)));
  return node;
}

function tail(text, lines) {
  const parts = String(text).split("\n");
  return parts.length <= lines ? String(text) : `… ${parts.length - lines} earlier lines\n${parts.slice(-lines).join("\n")}`;
}

const ANSWERS = { persist: "Always allowed", timeout: "Denied: nobody answered in time" };

function approvalNode(item, handlers) {
  if (item.state === "answered") {
    return el("p", "aside", ANSWERS[item.decision] || item.decision);
  }
  const shell = SHELL_TOOLS.has(item.tool);
  const card = el("div", "approval");
  card.tabIndex = 0;
  card.dataset.state = item.state;
  card.dataset.requestId = item.requestId;
  const title = shell ? "Run this command?" : `Allow ${item.tool.replaceAll("_", " ")}?`;
  card.setAttribute("role", "group");
  card.setAttribute("aria-label", title);
  card.appendChild(el("h3", "", title));
  card.appendChild(el("pre", "command", item.summary));
  const inProject = item.risk === "in-project-undoable";
  const undo = item.undo ? ` You can undo it: ${item.undo}.` : "";
  card.appendChild(el("p", "why", inProject ? `Stays inside the project.${undo}` : "It can change things outside the project, or things that cannot be undone."));
  if (item.reason && item.reason !== item.tool) card.appendChild(el("p", "why", `Asked because: ${item.reason}`));
  const actions = el("div", "actions");
  actions.appendChild(keyButton("btn primary", "Allow once", "1", () => handlers.answer(item.requestId, "once")));
  if (persistAllowed(item)) {
    actions.appendChild(keyButton("btn", "Always allow", "2", () => handlers.answer(item.requestId, "persist")));
  }
  actions.appendChild(keyButton("btn", "Deny", "3", () => handlers.answer(item.requestId, "deny")));
  card.appendChild(actions);
  return card;
}

function keyButton(className, label, key, onClick) {
  const node = button(className, label, onClick);
  node.appendChild(el("kbd", "", key));
  return node;
}

function endNode(item, handlers, text) {
  const word = RUN_END[item.status] || { title: item.status, detail: "", actions: [] };
  if (item.status === "completed") {
    const foot = el("div", "turn-foot");
    if (text) foot.appendChild(copyButton(() => text));
    if (item.elapsed) foot.appendChild(el("span", "", formatSeconds(item.elapsed * 1000)));
    return foot;
  }
  const box = el("div", "end-note");
  box.dataset.status = item.status;
  box.appendChild(el("strong", "", word.title));
  box.appendChild(el("span", "", item.error ? `${word.detail} ${item.error}` : word.detail));
  if (item.latest && word.actions.includes("continue")) {
    box.appendChild(button("btn", "Continue", () => handlers.continue()));
  }
  return box;
}

function itemNode(item, handlers) {
  switch (item.kind) {
    case "user":
      return el("div", "msg user", item.text);
    case "assistant": {
      const node = el("div", "msg assistant");
      renderText(node, item.text);
      return node;
    }
    case "tool":
      return toolNode(item);
    case "approval":
      return approvalNode(item, handlers);
    case "end":
      return endNode(item, handlers, item.answer);
    case "thinking": {
      const node = el("div", "thinking");
      node.append(el("span", "pulse"), el("span", "", "Thinking"), timer(item.startedAt));
      return node;
    }
    default:
      return el("p", "aside", item.text);
  }
}

// The view's items plus what follows from them: the answer an end belongs to, and the live line.
export function visibleItems(view) {
  const items = [];
  let answer = "";
  for (const item of view.items) {
    // An open question shows the command itself; once answered, the command's own line says the rest.
    if (item.waiting || (item.kind === "approval" && ["once", "deny"].includes(item.decision))) continue;
    if (item.kind === "user") answer = "";
    if (item.kind === "assistant") answer = item.text;
    items.push(item.kind === "end" ? { ...item, answer, latest: view.lastRun?.seq === item.id } : item);
  }
  const busy = view.items.some((item) => item.kind === "tool" && item.status === "running");
  if (view.running && !view.lastRun && !busy && pendingApprovals(view).length === 0) {
    items.push({ kind: "thinking", id: "live", startedAt: view.stepAt || Date.now() });
  }
  return items;
}

// Updates the transcript in place. A node is rebuilt only when its item changed, so an opened
// result, a text selection and the focus survive the events of a running turn.
export function renderTranscript(container, view, handlers) {
  const nearEnd = container.scrollHeight - container.scrollTop - container.clientHeight < 80;
  const old = new Map([...container.children].map((node) => [node.dataset.key, node]));
  const nodes = visibleItems(view).map((item, index) => {
    const key = `${view.id}:${index}`;
    const signature = JSON.stringify(item);
    const kept = old.get(key);
    if (kept && kept.signature === signature) return kept;
    const node = itemNode(item, handlers);
    node.dataset.key = key;
    node.signature = signature;
    return node;
  });
  nodes.forEach((node, index) => {
    const there = container.children[index];
    if (there === node) return;
    if (there && !nodes.includes(there)) there.replaceWith(node);
    else container.insertBefore(node, there || null);
  });
  while (container.children.length > nodes.length) container.lastElementChild.remove();
  if (nearEnd) container.scrollTop = container.scrollHeight;
}

// ---- Terminal view ----

const TERMINAL_CLASS = { user: "t-user", assistant: "t-text", tool: "t-run", approval: "t-attn" };
const MARKS = { queued: "·", running: "●", done: "✓", failed: "✗", refused: "!", "not-run": "–" };

// The same session as monospace lines, in the words of the inline terminal.
export function renderTerminal(container, view) {
  const nearEnd = container.scrollHeight - container.scrollTop - container.clientHeight < 80;
  const lines = view.items.flatMap((item) => terminalLines(item).map((line) => el("div", TERMINAL_CLASS[item.kind] || "t-muted", line)));
  container.replaceChildren(...lines);
  if (nearEnd) container.scrollTop = container.scrollHeight;
}

function terminalLines(item) {
  switch (item.kind) {
    case "user":
      return item.text.split("\n").map((line, index) => (index === 0 ? `> ${line}` : `  ${line}`));
    case "assistant":
      return item.text.split("\n").map((line) => `  ${line}`);
    case "tool": {
      const lines = [`${MARKS[item.status] || "·"} ${item.name}  ${callDetail(item)}  ${item.status}`.trimEnd()];
      if (item.status === "refused" && item.refusal) lines.push(`  ${item.refusal}`);
      return lines;
    }
    case "approval": {
      const head = `? allow ${item.tool}  ${item.summary}`;
      if (item.state === "answered") return [`${head}  → ${item.decision}`];
      return [head, persistAllowed(item) ? "  [1] once  [2] always  [3] no" : "  [1] once  [3] no"];
    }
    case "end": {
      const word = RUN_END[item.status];
      return [`■ ${word ? word.title.toLowerCase() : item.status}${item.error ? `  ${item.error}` : ""}`];
    }
    default:
      return [`· ${item.text}`];
  }
}

// Updates every running timer. Called once a second; cheap because it only changes text.
export function tickTimers(root, now = Date.now()) {
  for (const node of root.querySelectorAll("[data-started]")) {
    node.textContent = formatSeconds(now - Number(node.dataset.started));
  }
}
