// Wiring for the page: chats, the event stream, the message box, approvals and keys.
// The page holds no rules and no settings of its own; every change is a request to the engine.

import { ApiError, api, openEventStream, takeTokenFromLink } from "./api.js";
import { createAttachments, listen } from "./attach.js";
import { renderChatList } from "./chats.js";
import { createCommands, restOf } from "./commands.js";
import { accessLabel, accessRows, askCloud, closeMenu, contextLabel, contextRows, contextUse, keyNote, modelRows, openMenu, openRules, projectRows, reasoningLabel, reasoningRows } from "./controls.js";
import { createDictation } from "./dictate.js";
import { renderDetails } from "./details.js";
import { createEditor } from "./edit.js";
import { createFileView } from "./file.js";
import { createFind } from "./find.js";
import { applyRecord, emptyView, pendingApprovals, persistAllowed } from "./model.js";
import { createReview } from "./review.js";
import { createQueue } from "./queue.js";
import { createReader } from "./speak.js";
import { createTalk } from "./talk.js";
import { createMap } from "./map.js";
import { createMentions } from "./mentions.js";
import { createSettings, sends } from "./settings.js";
import { createNews, createTeller, permission } from "./tell.js";
import { el, renderTerminal, renderTranscript, showQuestion, tickTimers } from "./render.js";

const $ = (id) => document.getElementById(id);
const REFRESH_LIST_MS = 5000;
const RENDER_BATCH_MS = 16;
const FIND_MS = 10000; // for a found message to come with its chat
const MARK_MS = 2000;
const TITLE_CHARS = 80;
const STRAY_KEY_MS = 600;
const ON_MAC = /Mac/.test(navigator.platform);
// The native window (sophon-cli app) loads the same page with ?shell=app.
const IN_APP = new URLSearchParams(location.search).get("shell") === "app";

const state = {
  sessions: [],
  currentId: null,
  views: new Map(),
  facts: new Map(),
  stream: null,
  selection: 0,
  streamState: "closed",
  mode: "workspace",
  renderQueued: false,
  focusRequest: null,
  lookFor: null, // the found message to show: { id, seq, until }
  cardFocusedAt: 0,
  send: "enter", // or "command"
  listAsked: 0, // how often the list of chats was asked for, and which of them shows
  listShown: 0,
  posting: new Set(), // chats whose message is on its way to the server
  tell: true, // when a reply is ready and another window is in front
  rulesLater: new Set(), // projects whose AGENTS.md question was put off in this window
};

const review = createReview({
  get: (path) => api("GET", `/api/sessions/${encodeURIComponent(state.currentId)}/${path}`),
  ask: async (source) => {
    const id = state.currentId;
    const focus = $("message").value.trim();
    await api("POST", `/api/sessions/${encodeURIComponent(id)}/review`, { source, focus });
    if ($("message").value.trim() === focus) $("message").value = "";
    fitMessage();
    if (id !== state.currentId) return;
    setMode("workspace");
  },
  onMap: (source, data, steps) => {
    map.give(state.facts.get(state.currentId)?.project_root, source, data, steps);
    setMode("map");
  },
  report: (error) => report(error),
});

const map = createMap({
  get: (path) => api("GET", `/api/sessions/${encodeURIComponent(state.currentId)}/${path}`),
  ask: (text) => {
    const message = $("message");
    message.value = message.value.trim() ? `${message.value}\n${text}` : text;
    setMode("workspace");
    fitMessage();
  },
  open: (source, data, at) => {
    review.give(state.facts.get(state.currentId)?.project_root, source, data);
    setMode("review");
    review.reveal(at);
  },
  report: (error) => report(error),
  chat: () => {
    const view = currentView();
    return { id: state.currentId, items: view?.items || [], running: isRunning(view), root: state.facts.get(state.currentId)?.project_root || "" };
  },
});

const settings = createSettings({
  dialog: $("settings"),
  onMac: ON_MAC,
  load: () => api("GET", "/api/settings"),
  save: (kind, name, value) => api("POST", "/api/settings", { kind, name, value }),
  changed: applySettings,
  report: (text) => notice(text),
  inApp: IN_APP,
});

const teller = createTeller({
  // A browser that may not show messages: the switch in the settings is off then.
  away: () => state.tell && (IN_APP || permission() === "granted") && !document.hasFocus(),
  holds: (id) => queue.waits(id), // the next message goes by itself
  stuck: (id) => queue.has(id) && !queue.waits(id),
  show: createNews({ inApp: IN_APP, post: (body) => api("POST", "/api/app/attention", body) }),
});
addEventListener("focus", () => teller.back());

const attachments = createAttachments({
  box: $("chips"),
  chat: () => state.currentId,
  send: (id, file) => api("POST", `/api/sessions/${encodeURIComponent(id)}/files?name=${encodeURIComponent(file.name)}`, file),
  drop: (id, fileId) => api("POST", `/api/sessions/${encodeURIComponent(id)}/files/${encodeURIComponent(fileId)}/remove`, {}),
  takes: () => state.mode !== "review",
  seesImages: () => state.facts.get(state.currentId)?.images !== false,
  report: (text) => notice(text),
  tell: (text) => { $("chips-status").textContent = text; },
  field: $("message"),
});

const reader = createReader({
  report: (text) => notice(text),
  allowed: () => {
    if (dictation.recording()) notice("Finish the recording first: the microphone would hear the voice.");
    talk.end(); // its microphone would hear it too
    return !dictation.recording();
  },
});
addEventListener("pagehide", () => reader.stop()); // else the browser reads on without a page

const dictation = createDictation({
  button: $("dictate"), time: $("dictate-time"), dialog: $("speech"), field: $("message"),
  ask: (path, body) => api(body === undefined ? "GET" : "POST", `/api/dictation${path}`, body),
  starting: () => reader.stop(), // the microphone would hear it
  changed: () => $("message").dispatchEvent(new Event("input")),
  report: (text) => notice(text),
  tell: (text) => {
    $("notice").hidden = true; // what was wrong with the last recording
    $("chips-status").textContent = text;
  },
});

$("dictate").addEventListener("click", () => talk.end());
const talk = createTalk({
  button: $("talk"), label: $("talk-state"),
  ready: async () => {
    dictation.drop();
    reader.stop();
    if (queue.has(state.currentId)) {
      notice("A message still waits above the message box. Send it or take it back first.");
      return false;
    }
    const here = await dictation.ready();
    if (here) api("POST", "/api/dictation", { do: "prepare" }).catch(() => {}); // else it loads after the first sentence
    return here;
  },
  write: async (recording) => (await api("POST", "/api/dictation/audio", recording)).text,
  send: async (text) => {
    const files = attachments.ready();
    if (files === null) notice("A file is still being added.");
    const sent = files !== null && await sendText(text, files);
    if (!sent) { // what was said is not lost
      $("message").value = [$("message").value.trimEnd(), text].filter(Boolean).join(" ");
      fitMessage();
    }
    return sent;
  },
  read: (item) => reader.read(item.answer, item.id),
  stopReading: () => reader.stop(),
  running: () => currentView()?.running === true,
  report: (text) => notice(text),
  tell: (text) => { $("chips-status").textContent = text; },
});

const queue = createQueue({
  box: $("next"),
  chat: () => state.currentId,
  // The open chat says at once when its reply is done; the list can be older than that.
  isBusy: (id) => id === state.currentId && state.streamState === "live"
    ? isRunning(currentView())
    : state.sessions.some((session) => session.id === id && session.running),
  leave: () => $("message").focus(),
  post: async (id, text, files) => {
    await postMessage(id, text, files.map((file) => file.id));
    // The list says that the chat is idle until it is read again.
    const session = state.sessions.find((entry) => entry.id === id);
    if (session) session.running = true;
  },
  stop: (id) => { if (id === state.currentId) interrupt(); },
  edit: (id, text, files) => {
    if (!attachments.fits(files.length)) {
      notice("There are too many files for one message. Remove some of them first.");
      return false;
    }
    if (editor.on() && !editor.leave()) return false; // else Cancel would take this text away too
    attachments.giveBack(id, files);
    const message = $("message");
    message.value = [text, message.value].filter(Boolean).join("\n\n");
    message.dispatchEvent(new Event("input"));
    message.focus();
    return true;
  },
  report: (error) => (typeof error === "string" ? notice(error) : report(error)),
  tell: (text) => { $("chips-status").textContent = text; },
});

const editor = createEditor({
  box: $("editing"), field: $("message"),
  chat: () => state.currentId,
  post: (id, to, text) => sendAgain(id, { to, text }),
  changed: () => $("message").dispatchEvent(new Event("input")),
  report: (error) => report(error),
  tell: (text) => { $("chips-status").textContent = text; },
});

const fileView = createFileView({
  dialog: $("file"),
  get: (path, part, line) => api("GET", `/api/sessions/${encodeURIComponent(state.currentId)}/file?path=${encodeURIComponent(path)}&part=${part}${line ? `&line=${line}` : ""}`),
  mention: (path) => {
    const message = $("message");
    message.value = `${message.value}${/\S$/.test(message.value) ? " " : ""}${/\s/.test(path) ? `"${path}"` : `@${path}`} `; // an @name ends at a space
    setMode("workspace");
    message.dispatchEvent(new Event("input"));
  },
  report: (error) => report(error),
});

const commands = createCommands({
  own: [
    { name: "new", about: "Start a new chat", run: () => newChat() },
    { name: "model", about: "Choose the model", run: () => $("model-chip").click() },
    { name: "thinking", about: "Choose how hard the model thinks", run: () => press("reasoning-chip") },
    { name: "context", about: "Choose the context size", run: () => press("context-chip") },
    { name: "access", about: "Choose what commands may do", run: () => $("access-chip").click() },
    { name: "rules", about: "Read this project's AGENTS.md, and follow it or not", run: () => showRules() },
    { name: "review", about: "Look at changes and have them reviewed", run: () => setMode("review") },
    { name: "map", about: "Look at the project's code as a city", run: () => setMode("map") },
    { name: "instructions", about: "Your own instructions for every chat", run: () => settings.open("instructions").catch(report) },
    { name: "settings", about: "Keys, tools and more", run: () => settings.open().catch(report) },
  ],
  skills: async () => (await api("GET", `/api/sessions/${encodeURIComponent(state.currentId)}/skills`)).skills,
});

const handlers = {
  answer: (requestId, decision) => answerApproval(requestId, decision),
  continue: () => sendText("Continue from where you stopped."),
  readButton: reader.button,
  edit: (item) => editor.begin(item),
  again: (item) => {
    const id = state.currentId;
    editor.leave();
    if (!state.posting.has(id)) sendAgain(id, { to: item.id }).catch(report);
  },
};

const chatActions = {
  select: (id) => select(id).catch(report),
  rename: (id, title) => {
    const session = state.sessions.find((entry) => entry.id === id);
    if (session) session.title = title;
    renderStatus();
    return changeChat(id, "rename", { title });
  },
  remove: (id) => changeChat(id, "delete", {}),
};

function start() {
  const message = $("message");
  if (!takeTokenFromLink()) {
    notice("Open the link that sophon-cli serve printed. It carries the token this page needs.");
    message.disabled = true;
    $("send").disabled = true;
    return;
  }
  if (IN_APP) {
    document.body.classList.add("native");
    document.body.classList.toggle("mac", ON_MAC);
    $("project-card").disabled = false; // a browser page stays in the project that serve started in
    $("project-card").addEventListener("click", () => chooseProject());
  }
  $("new-key").textContent = ON_MAC ? "⌘N" : "Ctrl N";
  $("find").title = `Search all chats of this project (${ON_MAC ? "⌘K" : "Ctrl K"})`;
  $("settings-key").textContent = ON_MAC ? "⌘," : "Ctrl ,";
  $("open-settings").addEventListener("click", () => settings.open().catch(report));
  api("GET", "/api/settings").then(applySettings).catch(report);
  $("composer").addEventListener("submit", (event) => {
    event.preventDefault();
    if (state.mode === "review") return review.ask();
    if (editor.on()) {
      return void editor.send().then((sent) => {
        if (sent && attachments.ready()?.length !== 0) notice("The files you added are not part of the edited message. They go with your next one.");
      });
    }
    const text = message.value.trim();
    const files = attachments.ready();
    if (files === null) return notice("A file is still being added.");
    if (!text && !files.length) return;
    if (state.posting.has(state.currentId)) return; // Enter was pressed twice
    if (state.mode === "map" && !map.isFollowing()) setMode("workspace"); // the reply shows there
    if (isRunning(currentView()) || queue.waits(state.currentId)) sendLater(text, files);
    else sendText(text, files, sendLater);
  });
  listen({ page: document, zone: document.querySelector(".main"), input: $("attach-input"), button: $("attach"), field: message, add: addFiles, takes: () => state.mode !== "review" && !document.querySelector("dialog[open]") });
  message.addEventListener("input", () => {
    fitMessage();
    renderStatus(); // there is something to send, or no more
  });
  const mentions = createMentions({
    field: message, box: $("mentions"), changed: fitMessage,
    takes: () => Boolean(state.currentId) && state.mode !== "review",
    commands: (part) => commands.find(part),
    find: async (part) => (await api("GET", `/api/sessions/${encodeURIComponent(state.currentId)}/names?part=${encodeURIComponent(part)}`)).names,
    tell: (text) => { $("chips-status").textContent = text; },
  });
  message.addEventListener("keydown", (event) => {
    if (mentions.key(event)) return;
    if (sends(event, state.send, ON_MAC)) {
      event.preventDefault();
      $("composer").requestSubmit();
    }
  });
  $("interrupt").addEventListener("click", () => interrupt());
  $("new-session").addEventListener("click", () => newChat());
  $("notice-close").addEventListener("click", () => {
    $("notice").hidden = true;
  });
  $("toggle-details").addEventListener("click", toggleDetails);
  for (const button of document.querySelectorAll("[data-view]")) {
    button.addEventListener("click", () => setMode(button.dataset.view));
  }
  for (const button of document.querySelectorAll("[data-prompt]")) {
    button.addEventListener("click", () => sendText(button.dataset.prompt));
  }
  $("model-chip").addEventListener("click", () => chooseFrom("model-chip", "Model", modelRows, "model"));
  $("reasoning-chip").addEventListener("click", () => chooseFrom("reasoning-chip", "Thinking", reasoningRows, "reasoning"));
  $("context-chip").addEventListener("click", () => chooseFrom("context-chip", "Context size", contextRows, "context"));
  $("context-meter").addEventListener("click", toggleDetails);
  $("access-chip").addEventListener("click", () => chooseFrom("access-chip", "What commands may do", accessRows, "access"));
  $("rules-read").addEventListener("click", () => showRules());
  $("rules-show").addEventListener("click", () => showRules());
  $("rules-later").addEventListener("click", () => {
    state.rulesLater.add(state.facts.get(state.currentId)?.rules?.root);
    renderAll();
  });
  createFind({
    field: $("find"), list: $("found"), chats: $("session-list"),
    ask: (words) => api("GET", `/api/search?q=${encodeURIComponent(words)}`),
    open: (id, seq) => {
      state.lookFor = seq ? { id, seq, until: Date.now() + FIND_MS } : null;
      setMode("workspace");
      select(id).catch(report);
    },
    leave: () => $("message").focus(),
    report: (error) => report(error),
    tell: (text) => { $("chips-status").textContent = text; },
  });
  review.start();
  map.start();
  document.addEventListener("keydown", onKey);
  document.addEventListener("click", (event) => {
    const name = event.target.closest?.("[data-file]");
    if (!name) return;
    event.preventDefault(); // in the head of a tool's result it must not also open that
    fileView.open(name.dataset.file, Number(name.dataset.line) || 0);
  });
  loadSessions()
    .then(() => {
      // A reload goes on with the chat it left. A new window starts a new chat; the others are in the list.
      const open = state.sessions.find((session) => session.open);
      return open ? select(open.id) : createSession();
    })
    .catch(report);
  // A missed refresh is retried by the next one; the stream reports a server that is gone.
  setInterval(() => loadSessions().catch(() => {}), REFRESH_LIST_MS);
  setInterval(() => tickTimers(document), 1000);
}

function applySettings(data) {
  state.send = data.send;
  state.tell = data.tell;
  $("send").title = `Send (${data.send === "command" ? (ON_MAC ? "⌘Enter" : "Ctrl+Enter") : "Enter"})`;
  $("message").title = `${data.send === "command" ? `${ON_MAC ? "⌘Enter" : "Ctrl+Enter"} sends, Enter` : "Enter sends, Shift+Enter"} starts a new line, Esc stops`;
}

// ---- Chats ----

async function loadSessions() {
  const asked = (state.listAsked += 1);
  const data = await api("GET", "/api/sessions");
  if (asked < state.listShown) return; // a newer list was faster
  state.listShown = asked;
  state.sessions = data.sessions;
  teller.seen(state.sessions);
  queue.all().forEach((id) => queue.next(id));
  talk.polled(state.sessions.some((session) => session.id === state.currentId && session.running));
  renderList();
  renderStatus();
}

async function createSession() {
  const created = await api("POST", "/api/sessions", {});
  await loadSessions();
  await select(created.id);
}

// An empty chat is reused, so New chat does not pile up empty ones.
function newChat() {
  const empty = state.sessions.find((session) => {
    const view = state.views.get(session.id); // newer than the list, which is up to 5 s old
    return session.turns === 0 && !session.running && !(view && (view.running || view.items.length > 0));
  });
  (empty ? select(empty.id) : createSession()).then(() => $("message").focus()).catch(report);
}

async function changeChat(id, action, body) {
  try {
    await api("POST", `/api/sessions/${encodeURIComponent(id)}/${action}`, body);
    if (action === "delete") {
      if (id === state.currentId) closeStream();
      state.views.delete(id);
      state.facts.delete(id);
      attachments.forget(id);
      queue.forget(id);
    }
    await loadSessions();
    if (action === "delete" && id === state.currentId) newChat();
  } catch (error) {
    report(error);
    loadSessions().catch(() => {}); // the list shows what is true again
  }
}

function closeStream() {
  if (state.stream) state.stream.close();
  state.stream = null;
  state.streamState = "closed";
  state.selection += 1;
}

async function select(id) {
  if (state.lookFor?.id !== id) state.lookFor = null;
  if (state.currentId === id) return;
  closeStream();
  closeMenu();
  editor.leave();
  const selection = state.selection;
  talk.end();
  reader.stop();
  fileView.stop();
  state.currentId = id;
  if (!state.views.has(id)) state.views.set(id, Object.assign(emptyView(), { id }));
  renderAll();
  $("message").focus();
  await refreshFacts(id);
  if (state.selection !== selection) return; // another chat was chosen meanwhile, or this one again
  state.stream = openEventStream(
    id,
    state.views.get(id).seq,
    (frame) => onFrame(id, frame),
    (streamState) => {
      if (state.selection !== selection) return;
      state.streamState = streamState;
      renderStatus();
    },
  );
}

function onFrame(id, frame) {
  const view = state.views.get(id);
  if (!view) return;
  if (frame.event === "gap") {
    view.gap = true;
    if (id === state.currentId) scheduleRender();
    return;
  }
  const record = frame.data;
  const before = view.seq;
  applyRecord(view, record);
  if (record.type === "approval.request") {
    state.focusRequest = String(record.data.request_id);
    if (!document.hasFocus()) loadSessions().catch(() => {}); // or the user hears of it late; the list is read again soon
  }
  if (record.type === "turn.end") {
    if (id === state.currentId) $("notice").hidden = true;
    const session = state.sessions.find((entry) => entry.id === id);
    if (session && !view.running) session.running = false; // newer than the list
    queue.next(id);
    refreshFacts(id);
    loadSessions().catch(report);
  }
  if (id !== state.currentId) return;
  scheduleRender();
  if (view.seq !== before) talk.follow(view, record.type); // not one that a new connection repeats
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

// ---- Requests ----

function addFiles(files) {
  if (state.mode === "map") setMode("workspace");
  $("message").focus();
  attachments.add(files).catch(report);
}

const postMessage = (id, text, files) => api("POST", `/api/sessions/${encodeURIComponent(id)}/messages`, files.length ? { text, files } : { text });

// Sends the last message once more: { to: its number, text: a new text, or none }.
function sendAgain(id, body) {
  $("notice").hidden = true;
  state.posting.add(id);
  return api("POST", `/api/sessions/${encodeURIComponent(id)}/again`, body).finally(() => state.posting.delete(id));
}

// Does what a "/" command of the page says. False for a message, also one that names a skill.
// What was written after the command stays in the message box.
function isCommand(text) {
  if (!commands.run(text)) return false;
  messageLeft(text, restOf(text));
  return true;
}

function press(chip) {
  if ($(chip).hidden) notice("There is nothing to choose for this model.");
  else $(chip).click();
}

function messageLeft(text, rest = "") {
  if ($("message").value.trim() === text) $("message").value = rest;
  $("message").dispatchEvent(new Event("input")); // for its height, and the @names start afresh
  $("message").focus();
}

// Keeps the message until the running reply is done.
function sendLater(text, files) {
  const id = state.currentId;
  if (!id || isCommand(text)) return;
  const taken = attachments.take(id, files);
  if (!queue.add(id, text, taken)) return void attachments.giveBack(id, taken);
  $("notice").hidden = true;
  talk.end(); // it would read the reply aloud while the next one is on its way
  messageLeft(text);
  queue.next(id); // the reply may be done already
}

// Resolves true once the server took the message. busy(text, files) takes one that came too early.
function sendText(text, files = [], busy = null) {
  const id = state.currentId;
  if (!id || isCommand(text)) return Promise.resolve(false);
  if (state.posting.has(id)) return Promise.resolve(false);
  $("notice").hidden = true;
  state.posting.add(id);
  return postMessage(id, text, files)
    .finally(() => state.posting.delete(id))
    .then(() => {
      attachments.sent(id, files);
      messageLeft(text);
      $("transcript").scrollTop = $("transcript").scrollHeight;
      return true;
    })
    .catch((error) => {
      if (error instanceof ApiError && error.status === 409 && busy && id === state.currentId) {
        busy(text, files);
      } else if (error instanceof ApiError && error.status === 409) {
        notice("Sophon is still working on the last message. Stop it first, or wait for the reply.");
      } else {
        if (error instanceof ApiError && error.status === 410) attachments.lost(id, files);
        report(error);
      }
      return false;
    });
}

function interrupt() {
  if (!state.currentId) return;
  $("run-status").textContent = "Stopping";
  talk.stopped();
  queue.hold(state.currentId);
  api("POST", `/api/sessions/${encodeURIComponent(state.currentId)}/interrupt`, {}).catch(report);
  $("message").focus();
}

function answerApproval(requestId, decision) {
  $("message").focus();
  api("POST", `/api/approval/${encodeURIComponent(requestId)}`, { decision }).catch((error) => {
    if (error instanceof ApiError && error.status === 404) {
      notice("That question is already answered, or it timed out and was denied.");
    } else {
      report(error);
    }
  });
}

// ---- Settings of the chat ----

async function chooseFrom(chip, title, rows, kind) {
  if (closeMenu(true)) return;
  const id = state.currentId;
  try {
    const options = await api("GET", `/api/sessions/${encodeURIComponent(id)}/options`);
    if (id !== state.currentId) return;
    if (kind === "access" && options.access.locked) {
      notice("This project's settings fix the access level for this model.");
      return;
    }
    openMenu($(chip), title, rows(options), (name) => {
      const cloud = kind === "model" && options.models.find((item) => item.id === name && item.asks);
      if (cloud) askCloud($("cloud"), cloud, Number(options.daily_usd) || 0, () => changeSetting(id, kind, { name, cloud: true }));
      else changeSetting(id, kind, { name });
    }, kind === "model" ? keyNote(options) : "");
  } catch (error) {
    report(error);
  }
}

async function chooseProject() {
  if (closeMenu(true)) return;
  try {
    openMenu($("project-card"), "Open another project", projectRows(await api("GET", "/api/app/project")), openProject);
  } catch (error) {
    report(error);
  }
}

// Sophon starts again in the other folder, so this page goes away when the answer is yes.
async function openProject(path) {
  try {
    const { opening } = await api("POST", "/api/app/project", path === null ? {} : { path });
    if (opening) $("project").textContent = "Opening";
  } catch (error) {
    // A folder dialog can stay open longer than a request may take.
    if (path !== null || error instanceof ApiError) report(error);
  }
}

async function showRules() {
  const id = state.currentId;
  try {
    const { rules } = await api("GET", `/api/sessions/${encodeURIComponent(id)}/options`);
    if (id !== state.currentId) return;
    if (!rules.found) return notice("This project has no AGENTS.md.");
    openRules($("rules"), rules, (trusted) => changeSetting(id, "rules", { root: rules.root, trusted }));
  } catch (error) {
    report(error);
  }
}

async function changeSetting(id, kind, body) {
  try {
    const { facts } = await api("POST", `/api/sessions/${encodeURIComponent(id)}/${kind}`, body);
    state.facts.set(id, facts);
    renderAll();
    $("message").focus();
  } catch (error) {
    report(error);
    refreshFacts(id); // shows what is true now
  }
}

// ---- Keys ----

function onKey(event) {
  const command = ON_MAC ? event.metaKey : event.ctrlKey;
  const letter = event.key.toLowerCase();
  if ($("settings").open) {
    if (command && letter === ",") event.preventDefault(); // a browser has settings of its own
    return; // its keys are its own; Esc closes it and must not stop the turn
  }
  if (command && !event.altKey && !event.shiftKey) {
    if (letter === ",") {
      event.preventDefault();
      settings.open().catch(report);
    } else if (letter === "k") {
      event.preventDefault();
      $("find").focus();
      $("find").select();
    } else if (letter === "n") {
      event.preventDefault();
      newChat();
    } else if (letter === "q" && !ON_MAC && document.body.classList.contains("native")) {
      // macOS quits with Cmd+Q from the app menu; elsewhere the page offers Ctrl+Q.
      event.preventDefault();
      api("POST", "/api/app/quit", {}).catch(report);
    }
    return;
  }
  if ($("rules").open || $("file").open || $("cloud").open || $("speech").open) return; // Esc closes the dialog; it must not also stop the turn
  const view = currentView();
  if (event.key === "Escape") {
    if (event.repeat) return; // held down since it closed a dialog
    // Wherever the focus is: Safari's engine gives none to a button that is clicked.
    if (reader.stop() || dictation.drop() || talk.escape() || editor.leave()) {
      event.preventDefault();
    } else if (state.mode === "map" && event.target !== $("message") && map.leave()) {
      event.preventDefault(); // it must not also stop the running turn
    } else if (isRunning(view)) {
      event.preventDefault();
      interrupt();
    } else if (queue.waits(state.currentId)) {
      event.preventDefault(); // the reply is done, but the message is not on its way yet
      queue.hold(state.currentId);
    }
    return;
  }
  const card = event.target.closest ? event.target.closest(".approval") : null;
  const item = card && view && pendingApprovals(view).find((entry) => entry.requestId === card.dataset.requestId);
  if (!item) return;
  // The card takes the focus by itself. A sentence already under way goes on in the message box.
  if (Date.now() - state.cardFocusedAt < STRAY_KEY_MS) {
    if (event.key.length === 1) {
      event.preventDefault();
      $("message").value += event.key;
      $("message").focus();
      fitMessage();
    }
    return;
  }
  const decision = { 1: item.cut ? null : "once", 2: persistAllowed(item) ? "persist" : null, 3: "deny" }[event.key];
  if (!decision) return;
  event.preventDefault();
  if (decision !== "deny" && !inView(card.querySelector(".actions"))) {
    notice("This command is longer than the view. Scroll to its end before you allow it.");
    return;
  }
  answerApproval(item.requestId, decision);
}

function inView(node) {
  return node.getBoundingClientRect().top < $("transcript").getBoundingClientRect().bottom;
}

// ---- Rendering ----

// After a gap the view can take a subagent's turn for the main one; the server's word counts too.
function isRunning(view) {
  if (!view) return false;
  return view.running || (view.gap && Boolean(state.sessions.find((session) => session.id === view.id)?.running));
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
  const facts = state.facts.get(state.currentId);
  renderList();
  renderSettings(facts);
  attachments.draw();
  queue.draw();
  if (!view) return;
  const terminal = state.mode === "terminal";
  const reviewing = state.mode === "review";
  const mapping = state.mode === "map";
  $("review").hidden = !reviewing;
  $("map").hidden = !mapping;
  $("attach").hidden = reviewing;
  attachments.draw(); // in a review they wait for a message in the chat
  $("message").placeholder = reviewing ? "What should the review look at in particular? (optional)" : "Message Sophon";
  const empty = view.items.length === 0 && !view.running;
  $("welcome").hidden = terminal || reviewing || mapping || !empty;
  $("transcript").hidden = terminal || reviewing || mapping || empty;
  $("terminal-view").hidden = !terminal;
  if (terminal) renderTerminal($("terminal-view"), view);
  else renderTranscript($("transcript"), view, handlers);
  if (mapping) map.follow();
  if (!$("details").hidden) renderDetails(view, facts);
  if (state.focusRequest) focusApproval(state.focusRequest);
  if (state.lookFor) showFound(state.lookFor);
  renderStatus();
}

function renderStatus() {
  const view = currentView();
  const running = isRunning(view);
  const asking = Boolean(view && pendingApprovals(view).length > 0);
  const status = $("run-status");
  const label = state.streamState === "reconnecting" ? "Reconnecting" : asking ? "Needs your answer" : running ? "Working" : "";
  if (status.textContent !== label) status.textContent = label;
  status.dataset.state = asking ? "attention" : running ? "running" : "idle";
  $("interrupt").hidden = !running;
  // Both while there is something to send: it waits for the end of the reply.
  $("send").hidden = running && !$("message").value.trim() && attachments.ready()?.length === 0;
  $("title").textContent = chatTitle(state.sessions.find((session) => session.id === state.currentId));
}

// The server names a chat after its first message. Until its list says so, the page does the same.
function chatTitle(session) {
  if (session?.turns > 0) return session.title;
  const first = session && state.views.get(session.id)?.items.find((item) => item.kind === "user");
  return first ? (first.text || first.files[0]?.name || "New chat").replace(/\s+/g, " ").slice(0, TITLE_CHARS) : "New chat";
}

function renderList() {
  const rows = state.sessions.map((session) => {
    const view = state.views.get(session.id);
    // Only the open chat has a live stream; for the others the server's list is the truth.
    const live = Boolean(view && view.seq > 0 && session.id === state.currentId && state.streamState === "live");
    const asking = live ? pendingApprovals(view).length > 0 : session.asking;
    const running = live ? isRunning(view) : session.running;
    return {
      id: session.id,
      title: chatTitle(session),
      state: asking ? "attention" : running ? "running" : "idle",
      current: session.id === state.currentId,
      editable: session.turns > 0,
    };
  });
  renderChatList($("session-list"), rows, chatActions);
}

function renderSettings(facts) {
  if (!facts) return;
  $("project").textContent = (facts.project_root || "").split(/[\\/]/).filter(Boolean).pop() || "No project";
  $("project-card").title = facts.project_root || "";
  $("branch").hidden = !facts.branch;
  $("branch").textContent = facts.branch || "";
  $("model-chip").textContent = facts.model || "No model";
  $("reasoning-chip").hidden = !facts.reasoning?.offered;
  if (facts.reasoning?.offered) $("reasoning-chip").textContent = reasoningLabel(facts.reasoning);
  $("context-chip").hidden = !facts.context?.offered;
  if (facts.context?.offered) $("context-chip").textContent = contextLabel(facts.context);
  renderMeter(facts.context);
  const profile = facts.sandbox_profile;
  $("access-chip").textContent = accessLabel(profile);
  $("access-chip").title = `Commands run ${profile === "full" ? "without a sandbox" : "in a sandbox"}; network ${facts.network ? "on" : "off"}`;
  const rules = facts.rules || {};
  $("rules-bar").hidden = !(rules.found && rules.enabled && !rules.trusted) || state.rulesLater.has(rules.root);
  $("rules-show").hidden = !rules.found;
}

function renderMeter(context) {
  const meter = $("context-meter");
  meter.hidden = !context?.window;
  if (meter.hidden) return;
  const use = contextUse(currentView()?.filled || 0, context);
  $("context-used").textContent = use.text;
  meter.className = `context-meter ${use.level}`;
  meter.style.setProperty("--share", use.share.toFixed(1));
  meter.title = use.title;
  meter.setAttribute("aria-label", `Context: ${use.title}`);
}

function showFound({ id, seq, until }) {
  const late = Date.now() > until;
  if (late) state.lookFor = null;
  if (late || id !== state.currentId || $("transcript").hidden) return;
  const node = document.querySelector(`#transcript > [data-item="${seq}"]`);
  if (!node) return;
  state.lookFor = null;
  node.scrollIntoView({ block: "center" });
  node.classList.add("found-here");
  setTimeout(() => node.classList.remove("found-here"), MARK_MS);
}

function focusApproval(requestId) {
  const card = document.querySelector(`.approval[data-request-id="${CSS.escape(requestId)}"]`);
  if (!card || $("transcript").hidden) return; // it gets the focus once the chat shows
  state.focusRequest = null;
  // Someone who is typing keeps the message box; the card is still there to click.
  if ($("message").value === "" && document.activeElement !== card) {
    card.focus({ preventScroll: true });
    showQuestion($("transcript"), card);
    state.cardFocusedAt = Date.now();
  }
}

function fitMessage() {
  const message = $("message");
  message.style.height = "auto";
  message.style.height = `${message.scrollHeight}px`;
}

function toggleDetails() {
  const details = $("details");
  details.hidden = !details.hidden;
  $("shell").classList.toggle("with-details", !details.hidden);
  $("toggle-details").setAttribute("aria-expanded", String(!details.hidden));
  renderAll();
}

function setMode(mode) {
  state.mode = ["terminal", "review", "map"].includes(mode) ? mode : "workspace";
  if (state.mode !== "workspace") editor.leave();
  if (state.mode === "review") review.show(state.facts.get(state.currentId)?.project_root);
  for (const button of document.querySelectorAll("[data-view]")) {
    button.setAttribute("aria-selected", String(button.dataset.view === state.mode));
  }
  renderAll();
  if (state.mode === "map") map.show(state.facts.get(state.currentId)?.project_root);
  // An approval that came while the chat was hidden has the focus now.
  if (!document.activeElement?.closest(".approval")) $("message").focus();
}

function notice(text) {
  $("notice-text").textContent = text;
  $("notice").hidden = false;
}

function report(error) {
  notice(error instanceof ApiError ? error.message : `Could not reach Sophon: ${error.message || error}`);
}

start();
