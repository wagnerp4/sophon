// Wiring for the workspace page: sessions, the event stream, the composer, approvals and keys.
// The page holds no rules and no settings of its own; every change is a request to the engine.

import { ApiError, api, openEventStream, takeTokenFromLink } from "./api.js";
import { applyRecord, emptyView, pendingApprovals, persistAllowed, RUN_END } from "./model.js";
import { el, renderBanner, renderTerminal, renderTranscript, tickTimers } from "./render.js";

const $ = (id) => document.getElementById(id);
const REFRESH_LIST_MS = 5000;
const RENDER_BATCH_MS = 16;

const state = {
  sessions: [],
  currentId: null,
  views: new Map(),
  facts: new Map(),
  stream: null,
  streamState: "closed",
  mode: "workspace",
  renderQueued: false,
  focusRequest: null,
};

const handlers = {
  answer: (requestId, decision) => answerApproval(requestId, decision),
  stop: () => interrupt(),
  continue: () => sendText("Continue from where you stopped."),
};

function start() {
  if (!takeTokenFromLink()) {
    notice("Open the link that sophon-cli serve printed. It carries the token this page needs.");
    $("composer").querySelector("textarea").disabled = true;
    $("send").disabled = true;
    return;
  }
  // The native window (sophon-cli app) loads the same page with ?shell=app.
  if (new URLSearchParams(location.search).get("shell") === "app") {
    document.body.classList.add("native");
    // macOS quits with Cmd+Q from the app menu; elsewhere the page offers Ctrl+Q.
    if (!/Mac/.test(navigator.platform)) {
      document.addEventListener("keydown", (event) => {
        if (event.ctrlKey && !event.altKey && !event.shiftKey && event.key.toLowerCase() === "q") {
          event.preventDefault();
          api("POST", "/api/app/quit", {}).catch((error) => notice(error.message));
        }
      });
    }
  }
  $("composer").addEventListener("submit", (event) => {
    event.preventDefault();
    const text = $("message").value.trim();
    if (text) sendText(text);
  });
  $("message").addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
      event.preventDefault();
      $("composer").requestSubmit();
    }
  });
  $("interrupt").addEventListener("click", () => interrupt());
  $("new-session").addEventListener("click", () => createSession());
  for (const button of document.querySelectorAll(".view-switch [data-view]")) {
    button.addEventListener("click", () => setMode(button.dataset.view));
  }
  document.addEventListener("keydown", onKey);
  loadSessions().then(() => {
    if (state.sessions.length === 0) return createSession();
    return select(state.sessions[0].id);
  }).catch((error) => report(error));
  setInterval(() => loadSessions().catch(() => {}), REFRESH_LIST_MS);
  setInterval(() => tickTimers(document), 1000);
}

async function loadSessions() {
  const data = await api("GET", "/api/sessions");
  state.sessions = data.sessions;
  renderRail();
}

async function createSession() {
  const created = await api("POST", "/api/sessions", {});
  await loadSessions();
  await select(created.id);
}

async function select(id) {
  if (state.currentId === id) return;
  if (state.stream) state.stream.close();
  state.currentId = id;
  if (!state.views.has(id)) state.views.set(id, emptyView());
  const view = state.views.get(id);
  renderAll();
  try {
    const snapshot = await api("GET", `/api/sessions/${encodeURIComponent(id)}/snapshot`);
    state.facts.set(id, snapshot.facts);
  } catch (error) {
    report(error);
  }
  if (state.currentId !== id) return;
  state.stream = openEventStream(
    id,
    view.seq,
    (frame) => onFrame(id, frame),
    (streamState) => {
      state.streamState = streamState;
      renderStatus();
    },
  );
  renderAll();
}

function onFrame(id, frame) {
  const view = state.views.get(id);
  if (!view) return;
  if (frame.event === "gap") {
    view.gap = true;
    notice("Some earlier events were dropped from the server's buffer. The transcript may be incomplete.");
    return;
  }
  const record = frame.data;
  applyRecord(view, record);
  if (record.type === "approval.request" && state.currentId === id) {
    state.focusRequest = String(record.data.request_id);
  }
  if (record.type === "run.end") refreshFacts(id);
  if (id === state.currentId) scheduleRender();
}

async function refreshFacts(id) {
  try {
    const snapshot = await api("GET", `/api/sessions/${encodeURIComponent(id)}/snapshot`);
    state.facts.set(id, snapshot.facts);
    if (id === state.currentId) renderAll();
  } catch (error) {
    report(error);
  }
}

function sendText(text) {
  if (!state.currentId) return;
  if (text.startsWith("/")) {
    notice("Slash commands run in the terminal, not in the browser.");
    return;
  }
  api("POST", `/api/sessions/${encodeURIComponent(state.currentId)}/messages`, { text })
    .then(() => {
      if ($("message").value.trim() === text) $("message").value = "";
    })
    .catch((error) => {
      if (error instanceof ApiError && error.status === 409) {
        notice("Sophon is still working on the last message. Press Esc to stop it first.");
      } else {
        report(error);
      }
    });
}

function interrupt() {
  if (!state.currentId) return;
  api("POST", `/api/sessions/${encodeURIComponent(state.currentId)}/interrupt`, {}).catch(report);
}

function answerApproval(requestId, decision) {
  api("POST", `/api/approval/${encodeURIComponent(requestId)}`, { decision }).catch((error) => {
    if (error instanceof ApiError && error.status === 404) {
      notice("That approval is already answered, or it timed out and was denied.");
    } else {
      report(error);
    }
  });
}

function onKey(event) {
  if (event.key === "Escape") {
    const view = currentView();
    if (view && view.running) {
      event.preventDefault();
      interrupt();
    }
    return;
  }
  if (!["1", "2", "3"].includes(event.key)) return;
  if (event.target.closest && event.target.closest("textarea, input")) return;
  const card = event.target.closest ? event.target.closest(".approval") : null;
  if (!card || card.dataset.state !== "pending") return;
  const view = currentView();
  const item = view && pendingApprovals(view).find((entry) => entry.requestId === card.dataset.requestId);
  if (!item) return;
  const decision = { 1: "once", 2: persistAllowed(item) ? "persist" : null, 3: "deny" }[event.key];
  if (!decision) return;
  event.preventDefault();
  answerApproval(item.requestId, decision);
}

function currentView() {
  return state.currentId ? state.views.get(state.currentId) : null;
}

// Batches the events that arrive together into one render. A timer, not requestAnimationFrame:
// frames are paused in background tabs, and the transcript must still update there.
function scheduleRender() {
  if (state.renderQueued) return;
  state.renderQueued = true;
  setTimeout(() => {
    state.renderQueued = false;
    renderAll();
  }, RENDER_BATCH_MS);
}

function renderAll() {
  const view = currentView();
  const facts = state.currentId ? state.facts.get(state.currentId) : null;
  renderRail();
  if (view) {
    if (state.mode === "terminal") {
      renderTerminal($("terminal-view"), view);
    } else {
      renderTranscript($("transcript"), view, handlers);
    }
    renderBanner($("banner"), view, handlers);
    renderInspector(view, facts);
    if (state.focusRequest) focusApproval(state.focusRequest);
  }
  renderFacts(facts);
  renderStatus();
}

function renderStatus() {
  const view = currentView();
  const pill = $("run-pill");
  let label = "Idle";
  let stateName = "idle";
  if (view && pendingApprovals(view).length > 0) {
    label = "Needs your OK";
    stateName = "attention";
  } else if (view && view.running) {
    label = `Running · round ${view.round}`;
    stateName = "running";
  } else if (view && view.lastRun) {
    label = RUN_END[view.lastRun.status]?.title || view.lastRun.status;
  }
  if (state.streamState === "reconnecting") label += " · reconnecting";
  pill.textContent = label;
  pill.dataset.state = stateName;
  $("interrupt").disabled = !(view && view.running);
}

function focusApproval(requestId) {
  const card = document.querySelector(`.approval[data-request-id="${CSS.escape(requestId)}"]`);
  const typing = document.activeElement === $("message") && $("message").value !== "";
  if (card && !typing) {
    card.focus({ preventScroll: false });
    state.focusRequest = null;
  }
}

function renderRail() {
  const list = $("session-list");
  const rows = state.sessions.map((session) => {
    const item = el("li");
    const button = el("button");
    button.type = "button";
    if (session.id === state.currentId) button.setAttribute("aria-current", "true");
    button.appendChild(el("span", "title", session.title));
    const status = el("span", "status", session.running ? "running" : "idle");
    status.dataset.state = session.running ? "running" : "idle";
    button.appendChild(status);
    button.addEventListener("click", () => select(session.id));
    item.appendChild(button);
    return item;
  });
  list.replaceChildren(...rows);
}

function renderFacts(facts) {
  const project = facts && facts.project_root ? facts.project_root.split("/").filter(Boolean).pop() : "";
  $("project").textContent = project || "sophon";
  const branch = $("branch");
  branch.hidden = !(facts && facts.branch);
  branch.textContent = facts && facts.branch ? `/ ${facts.branch}` : "";
  const profile = facts && facts.sandbox_profile ? facts.sandbox_profile : "no profile";
  const network = facts && facts.network === true ? "net on" : "net off";
  $("sandbox-chip").textContent = `sandbox ${profile} · ${network}`;
  $("composer-sandbox").textContent = `sandbox ${profile}`;
  $("energy-chip").textContent = `energy ${facts && facts.energy ? facts.energy.regime : "local"}`;
  $("model-chip").textContent = facts && facts.model ? facts.model : "no model selected";
  renderSessionFacts(facts);
}

function renderSessionFacts(facts) {
  const list = $("session-facts");
  if (!facts) {
    list.replaceChildren();
    return;
  }
  const pairs = [
    ["Backend", facts.backend || "none"],
    ["Model", facts.model || "none"],
    ["Sandbox", `${facts.sandbox_mode || "?"} · ${facts.sandbox_profile || "none"}`],
    ["Network", facts.network === true ? "On" : facts.network === false ? "Off" : "Unknown"],
    ["New files at root", facts.root_create && facts.root_create.allowed ? "Allowed" : "Strict"],
    ["Hooks", hookSummary(facts.hooks || [])],
  ];
  const nodes = [];
  for (const [label, value] of pairs) {
    nodes.push(el("dt", "", label), el("dd", "", value));
  }
  list.replaceChildren(...nodes);
}

// The hook status lines end with one line per hook: "approved: ..." or "NOT approved: ...".
function hookSummary(lines) {
  const approved = lines.filter((line) => /^\s*approved:/.test(line)).length;
  const waiting = lines.filter((line) => /^\s*NOT approved:/.test(line)).length;
  if (approved === 0 && waiting === 0) return "none in this repo";
  return `${approved} approved${waiting ? `, ${waiting} not approved` : ""}`;
}

function renderInspector(view) {
  renderContext(view.context);
  renderChecks(view.checks);
  renderChanges(view.files);
}

function renderContext(context) {
  const box = $("context");
  if (!context) {
    box.replaceChildren(el("p", "muted", "No turn has finished yet."));
    return;
  }
  const span = Math.max(1, Number(context.window) || 1);
  const total = Number(context.total) || 0;
  const share = Math.round((total / span) * 100);
  const lines = [el("p", "bar-total", `${kTokens(total)} of ${kTokens(span)} · ${share}%`)];
  const list = el("div", "bars");
  for (const section of context.sections || []) {
    const line = el("div", "bar-line");
    line.appendChild(el("span", "", section.name));
    line.appendChild(el("span", "mono", kTokens(section.tokens)));
    const bar = el("div", "bar");
    const fill = el("span");
    fill.style.setProperty("--w", `${Math.min(100, (Number(section.tokens) / span) * 100).toFixed(1)}%`);
    bar.appendChild(fill);
    line.appendChild(bar);
    list.appendChild(line);
  }
  lines.push(list);
  if (context.method) lines.push(el("p", "muted", `Counted by ${context.method}.`));
  box.replaceChildren(...lines);
}

// completion.check carries counts, not a list: how many checks ran, and how the gate ended.
function renderChecks(checks) {
  if (!checks) return;
  const outcome = String(checks.outcome || "unknown");
  const line = `${checks.checks ?? 0} of ${checks.max_checks ?? "?"} checks run · ${outcome}`;
  $("checks").replaceChildren(el("p", "", line));
}

function renderChanges(files) {
  const list = $("changes");
  if (!files || files.size === 0) {
    list.replaceChildren(el("li", "muted", "No files changed yet."));
    return;
  }
  list.replaceChildren(...[...files.keys()].map((path) => el("li", "", path)));
}

function kTokens(count) {
  return count >= 1000 ? `${(count / 1000).toFixed(1)}k` : String(count);
}

function setMode(mode) {
  state.mode = mode === "terminal" ? "terminal" : "workspace";
  const layout = $("layout");
  layout.dataset.view = state.mode;
  $("transcript").hidden = state.mode === "terminal";
  $("terminal-view").hidden = state.mode !== "terminal";
  for (const button of document.querySelectorAll(".view-switch [data-view]")) {
    button.setAttribute("aria-selected", String(button.dataset.view === state.mode));
  }
  renderAll();
}

function notice(text) {
  const box = $("notice");
  box.textContent = text;
  box.hidden = false;
}

function report(error) {
  notice(error instanceof ApiError ? `${error.message} (${error.status})` : `Could not reach the server: ${error.message || error}`);
}

start();
