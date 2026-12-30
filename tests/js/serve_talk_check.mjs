// Checks the conversation: when speech begins and ends, and the round of listening, sending,
// waiting and reading.
import assert from "node:assert/strict";
import { fakePage, settle } from "./fake_page.mjs";

const { node } = fakePage();
const { emptyView } = await import("../../src/cli/serve/static/js/model.js");
const { createEar, createTalk, openMicrophone } = await import("../../src/cli/serve/static/js/talk.js");

// ---- The ear: steps of 50 ms ----
const talking = (i) => (i % 8 === 7 ? 0.004 : 0.1); // words have gaps, a fan has none
function listenTo(...parts) {
  const ear = createEar();
  const said = [];
  for (const [loudness, seconds] of parts) {
    for (let i = 0; i < seconds * 20; i += 1) {
      const word = ear.hear(typeof loudness === "function" ? loudness(i) : loudness, 50);
      if (said.at(-1) !== word) said.push(word);
    }
  }
  return said;
}
assert.deepEqual(listenTo([0.002, 1], [talking, 2], [0.002, 3]), ["quiet", "speaking", "done", "quiet"]);
assert.deepEqual(listenTo([0.002, 1], [talking, 1], [0.002, 1], [talking, 1], [0.002, 1]), ["quiet", "speaking"], "a breath does not end it");
assert.deepEqual(listenTo([0.002, 1], [0.2, 0.1], [0.002, 2]), ["quiet", "speaking", "noise", "quiet"], "a door");
assert.deepEqual(listenTo([0.002, 119]), ["quiet"]);
assert.deepEqual(listenTo([0.002, 120]), ["quiet", "nobody"]);
assert.deepEqual(listenTo([(i) => (i % 200 === 0 ? 0.2 : 0.002), 125]).at(-1), "nobody", "a clicking room is empty too");
assert.equal(listenTo([0.002, 100], [talking, 2], [0.002, 100]).includes("nobody"), false, "the two minutes start again");
assert.deepEqual(listenTo([talking, 296]).slice(0, 2), ["speaking", "done"], "never longer than the server takes");
assert.deepEqual(listenTo([0.02, 30]), ["quiet"], "a fan");
assert.deepEqual(listenTo([0.002, 5], [0.05, 30]).slice(-1), ["quiet"], "a fan that is switched on");
assert.deepEqual(listenTo([0.02, 30], [(i) => (i % 8 === 7 ? 0.022 : 0.12), 2], [0.02, 3]).slice(-2), ["done", "quiet"], "a loud room is not speech");
{
  const ear = createEar();
  let ms = 0;
  for (let i = 0; ear.hear(talking(i), 50) !== "done"; i += 1) ms += 50;
  assert.ok(ms + 15_000 < 300_000, "with the silence before it, it is what the server takes");
}
const word = listenTo([0.002, 1], [(i) => (i % 5 === 4 ? 0.005 : 0.05), 60], [0.002, 2]);
assert.deepEqual(word, ["quiet", "speaking", "done", "quiet"], "a long talk stays one");

// ---- The conversation ----
const button = Object.assign(node("button"), { classList: { on: new Set(), toggle(name, on) { on ? this.on.add(name) : this.on.delete(name); } } });
const label = node("span");
const log = [];
let isReady = true;
let running = false;
let words = "hello";
let sent = true;
let events = null;
let endReading = null;
let fail = null;
const microphone = { listen: () => log.push("listen"), rest: () => log.push("rest"), close: () => log.push("close") };
const talk = createTalk({
  button, label,
  ready: async () => isReady,
  write: async (sound) => { log.push(`write ${sound}`); if (words instanceof Error) throw words; return words; },
  send: async (text) => { log.push(`send ${text}`); return sent; },
  read: (item) => new Promise((resolve) => { log.push(`read ${item.answer}`); endReading = resolve; }),
  stopReading: () => { log.push("quiet"); endReading?.(false); },
  running: () => running,
  report: (text) => log.push(`! ${text}`),
  tell: () => {},
  sound: async (recording) => `sound of ${recording}`,
  open: async (given) => { if (fail) throw fail; events = given; return microphone; },
});
// The chat, as app.js hands it over.
const items = [{ kind: "user", id: 1 }, { kind: "assistant", id: 2, text: "Old." }, { kind: "end", id: 3, status: "completed" }];
const view = { ...emptyView(), items };
const say = (...more) => items.push({ kind: "user", id: items.length + 1 }, ...more.map((item, i) => ({ id: items.length + 2 + i, ...item })));
const began = () => {
  view.running = true;
  talk.follow(view, "turn.start");
};
const asks = (open) => {
  view.approvalById = new Map(open ? [["q", { state: "pending" }]] : []);
  view.items = [...items, ...view.approvalById.values()].map((item) => (item.state ? { kind: "approval", ...item } : item));
  talk.follow(view, "approval.request");
  view.items = items;
};
const over = async (status, text) => {
  say(...(text ? [{ kind: "assistant", text }] : []), ...(status ? [{ kind: "end", status }] : []));
  view.running = false;
  talk.follow(view, "turn.end");
  await rest();
};
const rest = async () => { for (let i = 0; i < 8; i += 1) await settle(); };
const press = async () => { button["on click"](); await rest(); };
const took = () => log.splice(0);

assert.equal(talk.escape(), false, "Esc has another meaning then");
began();
await over("completed", "x");
assert.deepEqual([took(), label.hidden, button.attributes["aria-pressed"]], [[], true, "false"]);

began();
asks(true);
assert.equal(label.hidden, true, "a question does not start a conversation");
asks(false);
view.running = false;
await press();
assert.deepEqual([took(), label.textContent, label.hidden, button.classList.on.has("on"), button.title], [["listen"], "Listening", false, true, "End the conversation"]);
events.heard("one");
await rest();
assert.deepEqual([took(), label.textContent], [["write sound of one", "send hello"], "Sophon works"]);
began();
asks(true);
assert.equal(label.textContent, "Answer on the screen");
asks(false);
assert.equal(label.textContent, "Sophon works");
await over("completed", "Hi.");
await rest();
assert.deepEqual([took(), label.textContent], [["read Hi."], "Reading aloud"], "it does not hear itself");
endReading(true);
await rest();
assert.deepEqual([took(), label.textContent], [["listen"], "Listening"]);

// Nothing was understood, a typed message, a stopped turn, an empty reply: it listens again.
words = "";
events.heard("two");
await rest();
assert.deepEqual(took(), ["write sound of two", "listen"]);
began();
assert.deepEqual([took(), label.textContent], [["rest"], "Sophon works"]);
await over("cancelled", "half");
assert.deepEqual(took(), ["listen"]);
began();
await over("completed", "");
assert.deepEqual(took(), ["rest", "listen"]);

// Esc stops the reading first, then the conversation.
began();
await over("completed", "Long.");
assert.equal(talk.escape(), true);
await rest();
assert.deepEqual([took(), label.textContent], [["rest", "read Long.", "quiet", "listen"], "Listening"]);
assert.equal(talk.escape(), true);
assert.deepEqual([took(), label.hidden], [["close"], true]);

// The button ends it too, also while it is read. What comes late is not sent.
await press();
began();
await over("completed", "Long.");
await press();
assert.deepEqual([took(), label.hidden], [["listen", "rest", "read Long.", "close", "quiet"], true]);
words = "late";
await press();
events.heard("three");
await press();
assert.deepEqual([took(), label.hidden], [["listen", "close", "write sound of three"], true]);

// Words that come after the end are not written down at all, nor after a typed message.
await press();
talk.end();
events.heard("too late");
await rest();
await press();
began();
events.heard("too late");
await rest();
assert.deepEqual(took(), ["listen", "close", "listen", "rest"]);

// Only what belongs to this message is read.
await over("", "Without tools.");
assert.deepEqual(took(), ["read Without tools."]);
endReading(true);
await rest();
began();
await over("truncated", "The first half");
endReading(true);
await rest();
assert.deepEqual(took(), ["listen", "rest", "read The first half", "listen"]);
began();
await over("", "");
assert.deepEqual([took(), label.hidden], [["rest", "close"], true], "no old answer when the turn had none");

// Stopped without a word about it: it listens again. The next turn is not a stopped one.
await press();
began();
talk.stopped();
await over("", "Half of");
began();
await over("", "Whole.");
assert.deepEqual(took(), ["listen", "rest", "listen", "rest", "read Whole."]);
talk.stopped();
endReading(true);
await rest();
talk.end();
took();

// No turn follows, because a hook blocked the message.
await press();
for (let i = 0; i < 5; i += 1) talk.polled(false);
assert.equal(label.textContent, "Listening");
began();
talk.polled(false);
talk.polled(true);
talk.polled(false);
talk.polled(false);
talk.polled(false);
assert.equal(label.textContent, "Sophon works", "the connection may be coming back");
asks(true);
talk.polled(false);
asks(true);
assert.equal(label.textContent, "Answer on the screen");
asks(false);
for (let i = 0; i < 4; i += 1) talk.polled(false);
assert.deepEqual([took().at(-1), label.hidden], ["! The conversation ended because no reply came.", true]);

// Whatever goes wrong switches the microphone off.
for (const [go, said] of [
  [async () => { sent = false; events.heard("four"); }, ["write sound of four", "send late", "close"]],
  [async () => { words = new Error("broken"); events.heard("five"); }, ["write sound of five", "close", "! broken"]],
  [async () => { began(); await over("error", ""); }, ["rest", "close"]],
  [async () => events.nobody(), ["close", "! The conversation ended because nobody spoke for 2 minutes."]],
  [async () => events.lost(), ["close", "! The microphone stopped."]],
]) {
  await press();
  took();
  await go();
  await rest();
  assert.deepEqual([took(), label.hidden], [said, true]);
}
fail = Object.assign(new Error("no"), { name: "NotAllowedError" });
await press();
assert.match(took()[0], /may not use the microphone/);
fail = null;
isReady = false;
await press();
assert.deepEqual([took(), label.hidden], [[], true], "the download comes first");
isReady = true;
button["on click"]();
button["on click"]();
await rest();
assert.deepEqual([took(), label.hidden], [["close"], true], "ended before the microphone was open");
running = true;
await press();
assert.deepEqual([took(), label.textContent], [[], "Sophon works"], "a running reply comes first");
talk.end();

// ---- The microphone, with a made-up browser ----
const track = { enabled: true, stops: 0, stop() { this.stops += 1; } };
Object.defineProperty(globalThis, "navigator", { value: { mediaDevices: { getUserMedia: async () => ({ getTracks: () => [track] }) } }, configurable: true });
let closed = 0;
let meter = null;
let modules = [];
globalThis.AudioContext = class {
  audioWorklet = { addModule: async (path) => modules.push(path) };
  destination = "speaker";
  createMediaStreamSource() { return { connect() {} }; }
  close() { closed += 1; }
  resume() { resumed += 1; }
};
globalThis.AudioWorkletNode = class {
  constructor(context, name) { this.name = name; this.port = {}; meter = this; }
  connect(to) { this.to = to; }
};
let recorders = 0;
globalThis.MediaRecorder = class {
  constructor() { globalThis.lastRecorder = this; recorders += 1; this.name = `r${recorders}`; this.state = "inactive"; this.on = {}; }
  addEventListener(type, run) { this.on[type] = run; }
  start() { this.state = "recording"; }
  stop() { if (this.state === "inactive") throw new Error("InvalidStateError"); this.state = "inactive"; queueMicrotask(() => { this.on.dataavailable({ data: this.name }); this.on.stop(); }); }
};
const got = [];
let nobody = 0;
let gone = 0;
let resumed = 0;
let watch = null;
globalThis.setInterval = (run) => { watch = run; return 1; };
globalThis.clearInterval = () => { watch = null; };
const real = await openMicrophone({ heard: async (blob) => got.push(await blob.text()), nobody: () => { nobody += 1; }, lost: () => { gone += 1; } });
assert.deepEqual([modules, meter.name, meter.to], [["/js/loudness.js"], "loudness", "speaker"]);
const pass = async (level, seconds) => {
  for (let i = 0; i < seconds * 20 && track.enabled; i += 1) meter.port.onmessage({ data: [typeof level === "function" ? level(i) : level, 50] });
  await rest();
};
meter.port.onmessage({ data: [0.5, 50] });
assert.equal(recorders, 0, "nothing before it listens");
real.listen();
await pass(0.001, 16);
assert.equal(recorders, 2, "silence is not kept");
await pass(talking, 20);
await pass(0.001, 2);
assert.deepEqual([got, recorders, track.enabled], [["r2"], 2, false], "one recording, and the microphone is quiet");
for (let i = 0; i < 100; i += 1) meter.port.onmessage({ data: [i < 60 ? talking(i) : 0, 50] });
await rest();
assert.deepEqual([got.length, recorders], [1, 2], "deaf while Sophon works and reads");
real.listen();
assert.equal(track.enabled, true);
await pass(talking, 0.1);
await pass(0.001, 2);
assert.deepEqual([got.length, recorders], [1, 4], "a door is thrown away");
real.rest();
await rest();
assert.equal(got.length, 1);
real.listen();
resumed = 0;
for (let i = 0; i < 5; i += 1) {
  watch();
  meter.port.onmessage({ data: [0, 50] });
}
watch();
assert.deepEqual([resumed, gone], [0, 0]);
watch();
assert.deepEqual([resumed, gone], [1, 0], "the sound thread is woken");
watch();
assert.deepEqual([resumed, gone], [1, 1], "a microphone that nobody listens to goes off");
lastRecorder.state = "inactive"; // the microphone was unplugged
real.close();
assert.equal(watch, null);
assert.deepEqual([track.stops, closed, nobody], [1, 1, 0]);

// What fails after the permission was given still switches the microphone off.
globalThis.AudioWorkletNode = class { constructor() { throw new Error("no sound thread"); } };
await assert.rejects(openMicrophone({}), /no sound thread/);
assert.deepEqual([track.stops, closed], [2, 2]);
delete navigator.mediaDevices.getUserMedia;
await assert.rejects(openMicrophone({}), /no access to a microphone/);

// ---- The loudness, as the sound thread measures it ----
let Meter = null;
const said = [];
globalThis.sampleRate = 48000;
globalThis.AudioWorkletProcessor = class { port = { postMessage: (data) => said.push(data) }; };
globalThis.registerProcessor = (name, made) => { Meter = made; };
await import("../../src/cli/serve/static/js/loudness.js");
const processor = new Meter();
for (let i = 0; i < 38; i += 1) assert.equal(processor.process([[new Float32Array(128).fill(i < 19 ? 0.5 : -0.5)]]), true);
for (let i = 0; i < 19; i += 1) processor.process([[]]);
assert.deepEqual(said.map(([level, ms]) => [level, Math.round(ms)]), [[0.5, 51], [0.5, 51], [0, 51]]);
