// Builds the page from a view. Model and tool text is untrusted: it only ever goes in through
// textContent, never as markup, and markdown becomes elements rather than HTML.

import { parseBlocks, parseInline } from "./markdown.js";
import { READ_TOOLS, RUN_END, WRITE_TOOLS, pendingApprovals, persistAllowed } from "./model.js";

const SHELL_TOOLS = new Set(["shell_exec", "shell"]);
const EDIT = "apply_edit";
const RESULT_LINES = 200;
const TERMINAL_OUTPUT_LINES = 8;
const QUOTE_DEPTH = 8;
const LONG_COMMAND_LINES = 12;
const LONG_COMMAND_CHARS = 800;
const GAP_TEXT = "Earlier parts of this chat are no longer in memory. What you see may be incomplete.";
// Control, bidirectional, zero-width and unusual blank characters: they can make a command read as another one.
const HIDDEN = /(?![ \t\n])[\p{Cc}\p{Cf}\p{Cs}\p{Cn}\p{Co}\p{Z}\u034f\u115f\u1160\u17b4\u17b5\u180b-\u180f\u2800\u3164\ufe00-\ufe0f\uffa0\u{16fe4}\u{1d159}]|[\u{e0000}-\u{e0fff}]/gu;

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

export function icon(name) {
  return document.getElementById(`icon-${name}`).content.cloneNode(true);
}

// The text with every hidden character written out, as in \u202e.
export function showHidden(text) {
  return String(text).replace(HIDDEN, (character) => {
    const code = character.codePointAt(0).toString(16);
    return code.length > 4 ? `\\u{${code}}` : `\\u${code.padStart(4, "0")}`;
  });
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
      parent.appendChild(fileOf(piece.text) ? fileButton(piece.text, "file-name") : el("code", "", piece.text));
    } else if (piece.type === "link") {
      const link = el("a", "", piece.text);
      // Opens in the system browser. The title shows where it goes, whatever its text says.
      link.href = piece.href;
      link.title = piece.href;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      parent.appendChild(link);
      const host = otherHost(piece.text, piece.href);
      if (host) parent.appendChild(el("span", "link-host", ` (${host})`));
    } else {
      const node = el(piece.type === "bold" ? "strong" : "em");
      renderInline(node, piece.text);
      parent.appendChild(node);
    }
  }
}

// The host a link goes to, when its text reads like an address of another one; else "".
export function otherHost(text, href) {
  if (!/\S[.\u3002\uff0e\uff61]\S|:\/\//.test(text)) return "";
  let host;
  try {
    host = new URL(href).host;
  } catch {
    return href;
  }
  const named = /^\s*(?:https?:\/\/)?([^\s/?#]+)/i.exec(text);
  return named && named[1].toLowerCase() === host ? "" : host;
}

export function renderText(parent, text, depth = 0) {
  for (const block of parseBlocks(text)) parent.appendChild(blockNode(block, depth));
}

function blockNode(block, depth) {
  switch (block.type) {
    case "code":
      return codeNode(block);
    case "rule":
      return el("hr");
    case "heading":
      return inlineNode(`h${Math.min(6, block.level + 2)}`, block.text);
    case "quote": {
      const quote = el("blockquote");
      if (depth < QUOTE_DEPTH) renderText(quote, block.text, depth + 1);
      else quote.appendChild(el("p", "", block.text));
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

// A word that names a file, as { path, line }: it has a folder or a known ending. Else null.
const FILE = /^((?:\.?\/)?(?:[\p{L}\p{N}_@.+\-]+\/)*[\p{L}\p{N}_@.+\-]*\.([A-Za-z][A-Za-z0-9]{0,7}))(?::(\d{1,7})(?:[:\-]\d+)?)?$/u;
const NO_FILE = /^(node|next|vue|nuxt|express|three)\.js$/i; // names of programs
const ENDINGS = new Set("c cc cpp css csv docx go h hpp html ini ipynb java jpeg jpg js json jsx kt lua md mjs pdf php png pptx ps1 py rb rs rst scss sh sql svelte swift toml ts tsx txt vue xlsx xml yaml yml".split(" "));

export function fileOf(text) {
  const found = text.length < 400 && FILE.exec(text);
  if (!found || NO_FILE.test(text) || (!found[1].includes("/") && !ENDINGS.has(found[2].toLowerCase()))) return null;
  return { path: found[1], line: Number(found[3]) || 0 };
}

// What names a file opens it. The page listens for a click on data-file.
export function fileButton(text, className, file = fileOf(text)) {
  const node = el("button", className, showHidden(text));
  node.type = "button";
  node.title = "Look at this file";
  node.dataset.file = file.path;
  if (file.line) node.dataset.line = String(file.line);
  return node;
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
  if (item.name === "editor_propose_edit" && item.status === "done" && item.result?.startsWith("applied:")) return "Edited";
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
  const path = item.args?.path;
  const isFile = READ_TOOLS.has(item.name) || WRITE_TOOLS.has(item.name); // others mean a folder, or a file that lies elsewhere
  if (isFile && typeof path === "string" && path === callDetail(item)) head.appendChild(fileButton(path, "detail file-name", { path }));
  else head.appendChild(el("code", "detail", showHidden(callDetail(item))));
  head.appendChild(toolState(item));
  node.appendChild(head);
  if (output) node.appendChild(el("pre", "result", tail(output, RESULT_LINES)));
  else if (item.status === "running") addLiveText(node, "result live-text", item.output);
  return node;
}

// The end of a text that still grows. It is empty, and not seen, until there is some.
function addLiveText(node, className, text) {
  node.liveText = el("pre", className, text || "");
  node.appendChild(node.liveText);
  node.setAttribute("aria-busy", "true"); // not read out piece by piece
}

function tail(text, lines) {
  const parts = String(text).split("\n");
  return parts.length <= lines ? String(text) : `… ${parts.length - lines} earlier lines\n${parts.slice(-lines).join("\n")}`;
}

// The command as the question shows it: nothing hidden, and no blank stretch that pushes a part of
// it out of sight.
export function commandText(summary) {
  const text = String(summary)
    .replace(/\n(?:[^\S\n\r]|\u2800|\r(?=\n)|\n){2,}\n/g, (gap) => {
      const count = gap.split("\n").length - 2;
      return count < 3 ? gap : `\n⋮ ${count} blank lines\n`;
    })
    .replace(/(?:[^\S\n]|\u2800){40,}/g, (gap) => ` ⋮ ${gap.length} blank characters ⋮ `);
  return showHidden(text);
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
  const edit = item.tool === EDIT;
  const what = edit ? "change" : "command";
  const title = edit ? "Apply this change?" : shell ? "Run this command?" : `Allow ${item.tool.replaceAll("_", " ")}?`;
  card.setAttribute("role", "group");
  card.setAttribute("aria-label", title);
  card.appendChild(el("h3", "", title));
  const command = commandText(item.summary);
  const lines = command.split("\n").length;
  const long = lines > LONG_COMMAND_LINES || command.length > LONG_COMMAND_CHARS;
  const size = lines > LONG_COMMAND_LINES ? `${lines} lines` : `${command.length} characters`;
  if (long && !item.cut) card.appendChild(el("p", "why", `This ${what} is long: ${size}. Read all of it before you allow it.`));
  card.appendChild(edit ? diffNode(command) : el("pre", "command", command));
  if (item.cwd && !edit) {
    const where = el("p", "why", "In ");
    where.appendChild(el("code", "", showHidden(item.cwd)));
    if (item.sandbox) where.appendChild(document.createTextNode(item.sandbox === "full" ? ", without a sandbox" : `, sandbox: ${item.sandbox}`));
    card.appendChild(where);
  }
  const inProject = item.risk === "in-project-undoable";
  const undo = item.undo ? ` You can undo it: ${item.undo}.` : "";
  card.appendChild(el("p", "why", inProject ? `Stays inside the project.${undo}` : "It can change things outside the project, or things that cannot be undone."));
  if (item.reason && item.reason !== item.tool) card.appendChild(el("p", "why", edit ? showHidden(item.reason) : `Asked because: ${item.reason}`));
  if (item.cut) card.appendChild(el("p", "why warn", "This command is too long to show in full, so it can only be denied here. Ask for a shorter one."));
  else if (long) card.appendChild(el("p", "why warn", `You are at the end of a long ${what} (${size}). Its start is above.`));
  const actions = el("div", "actions");
  if (!item.cut) actions.appendChild(keyButton("btn primary", edit ? "Apply" : "Allow once", "1", () => handlers.answer(item.requestId, "once")));
  if (persistAllowed(item)) {
    actions.appendChild(keyButton("btn", "Always allow", "2", () => handlers.answer(item.requestId, "persist")));
  }
  actions.appendChild(keyButton("btn", edit ? "Discard" : "Deny", "3", () => handlers.answer(item.requestId, "deny")));
  card.appendChild(actions);
  return card;
}

// The lines of a diff, coloured by what they do. The sign stays, so colour is not needed to read it.
function diffNode(diff) {
  const box = el("pre", "command diff");
  let inside = false;
  for (const line of diff.split("\n")) {
    if (line.startsWith("@@")) inside = true;
    const kind = !inside || line.startsWith("@@") ? "head" : line.startsWith("+") ? "add" : line.startsWith("-") ? "del" : "";
    box.appendChild(el("span", kind, `${line}\n`));
  }
  return box;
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
    if (text && handlers.readButton) foot.appendChild(handlers.readButton(text, item.id));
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

// One item that cannot be drawn must not hide the others, least of all a question.
function safeItemNode(item, handlers) {
  try {
    return itemNode(item, handlers);
  } catch (error) {
    console.error(error);
    return el("p", "aside", item.text || `This ${item.kind} could not be shown.`);
  }
}

function userNode(item, handlers) {
  const node = el("div", "user-turn");
  const said = el("div", "msg user");
  if (!item.files?.length) said.textContent = item.text;
  else {
    if (item.text) said.appendChild(el("div", "", item.text));
    const list = el("ul", "sent-files");
    for (const file of item.files) list.appendChild(el("li", "", showHidden(file.name)));
    said.appendChild(list);
  }
  const foot = el("div", "user-foot");
  if (item.text) foot.appendChild(copyButton(() => item.text));
  if (item.last && !item.fixed) foot.appendChild(button("link-button", "Edit", () => handlers.edit(item)));
  if (item.last) foot.appendChild(button("link-button", "Try again", () => handlers.again(item)));
  node.append(said, foot);
  return node;
}

function itemNode(item, handlers) {
  switch (item.kind) {
    case "user":
      return userNode(item, handlers);
    case "assistant": {
      const node = el("div", "msg assistant");
      renderText(node, item.text);
      if (item.live) node.setAttribute("aria-busy", "true"); // read out once it is complete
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
      const head = el("div", "thinking-head");
      head.append(el("span", "pulse"), el("span", "", "Thinking"), timer(item.startedAt));
      node.appendChild(head);
      addLiveText(node, "live-text", item.output);
      return node;
    }
    default:
      return el("p", "aside", item.text);
  }
}

// The view's items plus what follows from them: the answer an end belongs to, and the live line.
export function visibleItems(view) {
  const items = view.gap ? [{ kind: "note", id: "gap", text: GAP_TEXT }] : [];
  let answer = "";
  const last = view.running ? null : view.items.findLast((item) => item.kind === "user");
  for (const item of view.items) {
    // An open question shows the command itself; once answered, the command's own line says the rest.
    if (item.waiting || (item.kind === "approval" && ["once", "deny"].includes(item.decision))) continue;
    if (item.kind === "user") answer = "";
    if (item.kind === "assistant") answer = item.text;
    if (item === last) items.push({ ...item, last: true });
    else items.push(item.kind === "end" ? { ...item, answer, latest: view.lastRun?.seq === item.id } : item);
  }
  const busy = view.items.some((item) => item.kind === "tool" && item.status === "running");
  if (view.running && view.partial?.text) {
    items.push({ kind: "assistant", id: "live", text: view.partial.text, live: true });
  } else if (view.running && !view.lastRun && !busy && pendingApprovals(view).length === 0) {
    items.push({ kind: "thinking", id: "live", startedAt: view.stepAt || Date.now(), output: view.partial?.thinking });
  }
  return items;
}

// Brings a reply that is being written up to date. Its leading parts that did not change stay the
// same nodes, so text that is selected in them stays selected.
function updateReply(shown, next, live) {
  const parts = [...next.children];
  let same = 0;
  while (same < parts.length && shown.children[same]?.isEqualNode(parts[same])) same += 1;
  while (shown.children.length > same) shown.lastElementChild.remove();
  shown.append(...parts.slice(same));
  if (!live) shown.removeAttribute("aria-busy");
  return shown;
}

// Updates the transcript in place. A node is rebuilt only when its item changed, so an opened
// result, a text selection and the focus survive the events of a running turn.
export function renderTranscript(container, view, handlers) {
  const nearEnd = container.scrollHeight - container.scrollTop - container.clientHeight < 80;
  const old = new Map([...container.children].map((node) => [node.dataset.key, node]));
  const asked = new Set([...container.children].map((node) => node.dataset.requestId));
  const nodes = visibleItems(view).map((item, index) => {
    const key = `${view.id}:${index}`;
    const signature = JSON.stringify(item);
    const kept = old.get(key);
    if (kept && kept.signature === signature) return kept;
    const frame = JSON.stringify({ ...item, output: undefined });
    if (kept?.liveText && kept.frame === frame) {
      kept.liveText.textContent = item.output || ""; // the rest stays: a pulse, a timer, a selection
      kept.signature = signature;
      return kept;
    }
    const made = safeItemNode(item, handlers);
    const node = kept?.live && item.kind === "assistant" ? updateReply(kept, made, item.live) : made;
    node.live = item.live === true;
    node.dataset.key = key;
    node.dataset.item = String(item.id);
    node.signature = signature;
    node.frame = frame;
    return node;
  });
  nodes.forEach((node, index) => {
    const there = container.children[index];
    if (there === node) return;
    if (there && !nodes.includes(there)) there.replaceWith(node);
    else container.insertBefore(node, there || null);
  });
  while (container.children.length > nodes.length) container.lastElementChild.remove();
  if (!nearEnd) return;
  container.scrollTop = container.scrollHeight;
  const question = nodes.find((node) => node.className === "approval" && !asked.has(node.dataset.requestId));
  if (question) showQuestion(container, question);
}

// Brings a question into view. One that is taller than the view shows its start, so whoever answers
// has passed the whole command on the way to the buttons.
export function showQuestion(container, card) {
  const view = container.getBoundingClientRect();
  const box = card.getBoundingClientRect();
  if (box.height > view.height) container.scrollTop += box.top - view.top;
  else if (box.bottom > view.bottom) container.scrollTop += box.bottom - view.bottom;
  else if (box.top < view.top) container.scrollTop += box.top - view.top;
}

// ---- Terminal view ----

const TERMINAL_CLASS = { user: "t-user", assistant: "t-text", tool: "t-run", approval: "t-attn" };
const MARKS = { queued: "·", running: "●", done: "✓", failed: "✗", refused: "!", "not-run": "–" };

// The same session as monospace lines, in the words of the inline terminal.
export function renderTerminal(container, view) {
  const nearEnd = container.scrollHeight - container.scrollTop - container.clientHeight < 80;
  const items = view.running && view.partial?.text ? [...view.items, { kind: "assistant", text: view.partial.text }] : view.items;
  const lines = items.flatMap((item) => terminalLines(item).map((line) => el("div", TERMINAL_CLASS[item.kind] || "t-muted", line)));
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
      const lines = [`${MARKS[item.status] || "·"} ${item.name}  ${showHidden(callDetail(item))}  ${item.status}`.trimEnd()];
      if (item.status === "refused" && item.refusal) lines.push(`  ${item.refusal}`);
      if (item.output) lines.push(...item.output.split("\n").slice(-TERMINAL_OUTPUT_LINES).map((line) => `  ${line}`));
      return lines;
    }
    case "approval": {
      const head = `? allow ${item.tool}  ${showHidden(item.summary)}`;
      if (item.state === "answered") return [`${head}  → ${item.decision}`];
      return [head, "  Switch to Chat to answer."];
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
