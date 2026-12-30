// Checks the microphone button: recording, throwing away, late answers, the first download.
import assert from "node:assert/strict";
import { fakePage, settle } from "./fake_page.mjs";

const { node } = fakePage();
const { clock, createDictation, insertAt, toPcm, whyNot } = await import("../../src/cli/serve/static/js/dictate.js");

assert.deepEqual(insertAt("", 0, 0, "Hi."), { text: "Hi.", caret: 3 });
assert.deepEqual(insertAt("ab cd", 2, 2, "x"), { text: "ab x cd", caret: 4 });
assert.deepEqual(insertAt("say OLD.", 4, 7, "new"), { text: "say new.", caret: 7 });
assert.equal(insertAt("ab", 1, 1, "x").text, "a x b");
assert.deepEqual([0, 9_999, 61_000, 300_000].map(clock), ["0:00", "0:09", "1:01", "5:00"]);
const pcm = new DataView(await toPcm(new Float32Array([0, 1, -1, 2, 0.5])).arrayBuffer());
assert.deepEqual([0, 1, 2, 3, 4].map((i) => pcm.getInt16(i * 2, true)), [0, 32767, -32767, 32767, 16384]);
assert.equal(toPcm(new Float32Array(301 * 16000)).size, 300 * 16000 * 2, "what the server takes");
assert.match(whyNot({ name: "NotAllowedError" }), /System Settings/);

const listens = (item) => Object.assign(item, { classList: { on: new Set(), toggle(name, on) { on ? this.on.add(name) : this.on.delete(name); } } });
const button = listens(node("button"));
const time = node("span");
const dialog = Object.assign(node("dialog"), { open: false, showModal() { this.open = true; }, close() { this.open = false; } });
const field = Object.assign(node("textarea"), { value: "", selectionStart: 0, selectionEnd: 0, setSelectionRange(a, b) { this.selectionStart = a; this.selectionEnd = b; } });
let closed = 0;
let allow = async () => ({ getTracks: () => [{ stop() { closed += 1; } }] });
const navigatorNow = { mediaDevices: { getUserMedia: (...args) => allow(...args) } };
Object.defineProperty(globalThis, "navigator", { value: navigatorNow, configurable: true });
globalThis.MediaRecorder = class {
  constructor(stream) { this.stream = stream; this.state = "inactive"; this.on = {}; this.mimeType = "audio/x"; }
  addEventListener(type, run) { this.on[type] = run; }
  start() { this.state = "recording"; }
  stop() { if (this.state === "inactive") throw new Error("InvalidStateError"); this.state = "inactive"; queueMicrotask(() => { this.on.dataavailable({ data: "abc" }); this.on.stop(); }); }
};
let model = { state: "ready", size: 1.6e9, done: 0, error: "" };
let answer = async () => ({ text: "hello there" });
const asked = [];
const told = [];
let changes = 0;
let starts = 0;
const ask = async (path, body) => { asked.push([path, body]); return path ? answer() : { ...model }; };
const dictation = createDictation({ button, time, dialog, field, ask, starting: () => { starts += 1; }, changed: () => { changes += 1; }, report: (text) => told.push(text), tell: () => {}, sound: async (blob) => `sound of ${blob.size}` });
const rest = async () => { for (let i = 0; i < 6; i += 1) await settle(); };
const press = async () => { button["on click"](); await rest(); };
const is = () => button.attributes["aria-label"];
const all = (item) => [item, ...item.children.flatMap(all)];
const inDialog = (text) => all(dialog).find((item) => item.tag === "button" && item.textContent === text);

assert.equal(dictation.drop(), false, "Esc has another meaning then");
await press();
assert.deepEqual([is(), time.hidden, button.classList.on.has("recording")], ["Stop and write it down", false, true]);
assert.deepEqual(asked, [["", undefined], ["", { do: "prepare" }]]);
field.value = "Say";
field.setSelectionRange(3, 3);
await press();
assert.deepEqual([field.value, is(), time.hidden, closed, changes, button.disabled], ["Say hello there", "Dictate", true, 1, 1, false]);
assert.deepEqual(asked.at(-1), ["/audio", "sound of 3"]);

assert.deepEqual([starts, dictation.recording()], [1, false]);
{
  const allowed = allow;
  let permit = null;
  allow = () => new Promise((resolve) => { permit = resolve; });
  button["on click"]();
  await rest();
  assert.equal(dictation.recording(), true, "also while the browser asks for the microphone");
  assert.equal(dictation.drop(), true);
  assert.equal(is(), "Dictate");
  const lights = closed;
  permit(await allowed());
  await rest();
  assert.deepEqual([is(), closed, dictation.recording()], ["Dictate", lights + 1, false], "allowed too late: no recording");
  allow = allowed;
  closed = 1;
}
const before = asked.length;
await press();
assert.equal(dictation.drop(), true);
assert.equal(dictation.drop(), true, "a second Esc is harmless");
await rest();
assert.deepEqual([field.value, is(), closed, asked.length], ["Say hello there", "Dictate", 2, before + 2], "nothing is written down");

answer = async () => ({ text: "" });
await press();
await press();
assert.match(told.at(-1), /Nothing was heard/);
answer = async () => { throw new Error("the recording could not be written down"); };
await press();
await press();
assert.match(told.at(-1), /^the recording could not be written down\. Click the microphone/);
assert.deepEqual([is(), time.hidden, time.textContent, button.classList.on.has("failed")], ["Try the same recording again", false, "Try again", true]);
const sent = asked.length;
answer = async () => ({ text: "at last" });
await press();
assert.deepEqual([field.value, is(), asked.length], ["Say hello there at last", "Dictate", sent + 1], "nothing is recorded again");
answer = async () => { throw new Error("broken"); };
await press();
await press();
await press();
assert.deepEqual([told.at(-1), is()], ["broken. The recording is gone.", "Dictate"], "a second failure does not hold the button");
await press();
await press();
assert.equal(dictation.drop(), true);
assert.deepEqual([is(), dictation.drop()], ["Dictate", false]);

// A forgotten recording ends by itself, and is written down.
answer = async () => ({ text: "long" });
const now = Date.now;
await press();
Date.now = () => now() + 300_000;
await new Promise((resolve) => setTimeout(resolve, 300));
await rest();
Date.now = now;
assert.deepEqual([field.value, is()], ["Say hello there at last long", "Dictate"]);

let reply;
answer = () => new Promise((resolve) => { reply = resolve; });
await press();
await press();
assert.deepEqual([is(), button.disabled, dictation.drop()], ["Writing down", true, false]);
await press();
assert.equal(is(), "Writing down", "a second click starts nothing");
field.value = "Typed on";
field.setSelectionRange(8, 8);
reply({ text: "late" });
await rest();
assert.equal(field.value, "Typed on late");

allow = async () => { throw Object.assign(new Error("no"), { name: "NotAllowedError" }); };
await press();
assert.deepEqual([is(), button.disabled], ["Dictate", false]);
assert.match(told.at(-1), /may not use the microphone/);
allow = async () => ({ getTracks: () => [{ stop() { closed += 1; } }] });
const Recorder = globalThis.MediaRecorder;
globalThis.MediaRecorder = class { constructor() { throw new Error("no such format"); } };
const open = closed;
await press();
assert.deepEqual([told.at(-1), closed, is()], ["no such format", open + 1, "Dictate"], "the microphone is off again");
globalThis.MediaRecorder = Recorder;
delete navigatorNow.mediaDevices;
await press();
assert.match(told.at(-1), /no access to a microphone/);

// A download in the background that fails says so.
model = { ...model, state: "loading", done: 1 };
await press();
dialog.close();
model = { ...model, state: "missing", error: "it broke off" };
await new Promise((resolve) => setTimeout(resolve, 1100));
assert.deepEqual([dialog.open, told.at(-1)], [false, "it broke off"]);
model = { ...model, error: "" };

// The first time: a question, then the download.
model = { ...model, state: "missing" };
await press();
assert.equal(dialog.open, true);
assert.match(dialog.textContent, /1\.6 GB/);
assert.equal(asked.some(([, body]) => body?.do === "download"), false, "not before the user says so");
inDialog("Not now")["on click"]();
assert.equal(dialog.open, false);
model = { ...model, error: "no connection" };
await press();
assert.match(dialog.textContent, /no connection/);
model = { ...model, state: "loading", done: 8e8, error: "" };
inDialog("Try again")["on click"]();
await rest();
assert.deepEqual(asked.at(-1), ["", { do: "download" }]);
assert.match(dialog.textContent, /0\.80 of 1\.60 GB/);
model = { ...model, state: "ready" };
await new Promise((resolve) => setTimeout(resolve, 1100));
assert.deepEqual([dialog.open, told.at(-1)], [false, "The speech model is here. Click the microphone and speak."]);
