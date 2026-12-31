// Checks the settings dialog: which key sends, a change and its answer, and that a key is not kept.
import assert from "node:assert/strict";
import { fakePage, settle } from "./fake_page.mjs";

const { node } = fakePage();
const dialog = node("dialog");
dialog.showModal = () => { dialog.open = true; };
dialog.close = () => { dialog.open = false; };
const all = (item) => [item, ...item.children.flatMap(all)];
dialog.querySelector = (what) => all(dialog).find((item) => `.${item.className}` === what) || null;
document.getElementById = (id) => all(dialog).find((item) => item.id === id) || null;
const { createSettings, keyState, sends } = await import("../../src/cli/serve/static/js/settings.js");

const press = (more) => ({ key: "Enter", isComposing: false, shiftKey: false, metaKey: false, ctrlKey: false, ...more });
assert.equal(sends(press(), "enter", true), true);
assert.equal(sends(press({ shiftKey: true }), "enter", true), false);
assert.equal(sends(press({ isComposing: true }), "enter", true), false);
assert.equal(sends(press({ key: "a" }), "enter", true), false);
assert.equal(sends(press(), "command", true), false, "Enter starts a new line");
assert.equal(sends(press({ metaKey: true }), "command", true), true);
assert.equal(sends(press({ ctrlKey: true }), "command", true), false);
assert.equal(sends(press({ ctrlKey: true }), "command", false), true);
assert.equal(keyState({ saved: true, removable: false, outside: "OPENAI_API_KEY" }), "Set as OPENAI_API_KEY where Sophon was started");

const base = {
  send: "enter", tell: true, key_file: "/k/.env", settings_file: "/s.json", version: "1", said: "",
  instructions: "Be brief.", instructions_file: "/i.md", instructions_limit: 8000,
  tools: [{ id: "shell", name: "Commands", about: "Run.", on: false, needs: "" }, { id: "github", name: "GitHub", about: "Read.", on: true, needs: "Needs a key." }],
  keys: [{ id: "openai", name: "OpenAI", page: "https://x.example/keys", saved: false, removable: false, outside: "" }],
};
const sent = [];
const seen = [];
const told = [];
let answer = async () => base;
const settings = createSettings({
  dialog, onMac: true,
  load: async () => base,
  save: (...change) => { sent.push(change); return answer(); },
  changed: (data) => seen.push(data.send),
  report: (text) => told.push(text),
});
const at = (id) => document.getElementById(id);
const click = async (id) => { at(id)["on click"](); await settle(); };

await settings.open();
assert.equal(dialog.open, true);
assert.equal(document.activeElement.id, "set-tab-general");
answer = async () => ({ ...base, send: "command" });
await click("set-send");
assert.deepEqual(sent.pop(), ["send", "send", "command"]);
assert.equal(at("set-send").attributes["aria-checked"], "true");
assert.equal(seen.at(-1), "command");

// A browser asks before the switch counts, and a refusal changes nothing.
let answered = "denied";
globalThis.Notification = class { static permission = "default"; static async requestPermission() { this.permission = answered; } };
await click("set-tab-general");
assert.equal(at("set-tell").attributes["aria-checked"], "false", "not allowed yet");
sent.length = 0;
await click("set-tell");
assert.equal(sent.length, 0);
assert.match(dialog.textContent, /browser does not allow it/);
[Notification.permission, answered] = ["default", "granted"];
answer = async () => base;
await click("set-tell");
assert.deepEqual(sent.pop(), ["tell", "tell", true]);
assert.equal(at("set-tell").attributes["aria-checked"], "true");
await click("set-tell");
assert.deepEqual(sent.pop(), ["tell", "tell", false]);

await click("set-tab-tools");
assert.match(dialog.textContent, /Needs a key/);
answer = async () => { throw new Error("the disk is full"); };
await click("set-tool-shell");
assert.deepEqual(sent.pop(), ["tool", "shell", true]);
assert.equal(at("set-tool-shell").attributes["aria-checked"], "false", "a failed change shows what is true");
assert.match(dialog.textContent, /the disk is full/);

await click("set-tab-keys");
assert.doesNotMatch(dialog.textContent, /disk is full/, "a message belongs to its section");
await click("set-tab-tools");
assert.doesNotMatch(dialog.textContent, /disk is full/, "and is gone when the user comes back");
await click("set-tab-keys");
await click("set-key-openai");
assert.equal(document.activeElement.id, "set-value-openai");
assert.equal(at("set-value-openai").type, "password");
const form = all(dialog).find((item) => item.tag === "form");
const submit = async (value) => {
  at("set-value-openai").value = value;
  all(dialog).find((item) => item.tag === "form")["on submit"]({ preventDefault() {} });
  await settle();
};
assert.ok(form);
await submit("  ");
assert.equal(sent.length, 0, "an empty field sends nothing");
await submit("bad key");
assert.ok(at("set-value-openai"), "after a refusal the field is still open");
assert.equal(at("set-value-openai").value, undefined, "and empty");
answer = async () => ({ ...base, said: "Saved.", keys: [{ ...base.keys[0], saved: true, removable: true }] });
await submit(" sk-1 ");
assert.deepEqual(sent.pop(), ["key", "openai", "sk-1"]);
assert.equal(at("set-value-openai"), null);
assert.equal(document.activeElement.id, "set-key-openai");
assert.match(dialog.textContent, /Saved\./);
await click("set-drop-openai");
assert.deepEqual(sent.pop(), ["key", "openai", null]);

// The user's own text: kept while another section is open, and saved as it is.
await click("set-tab-instructions");
const type = (text) => { at("set-instructions").value = text; at("set-instructions")["on input"](); };
assert.equal(at("set-instructions").value, "Be brief.");
assert.doesNotMatch(dialog.textContent, /About that file/);
type("Answer in German.");
await click("set-tab-tools");
await click("set-tab-instructions");
assert.equal(at("set-instructions").value, "Answer in German.", "what is typed stays");
answer = async () => { throw new Error("the disk is full"); };
await click("set-keep");
assert.equal(at("set-instructions").value, "Answer in German.", "also after a failure");
assert.match(dialog.textContent, /the disk is full/);
answer = async () => ({ ...base, instructions: "Answer in German.", said: "Saved. They count from your next message." });
await click("set-keep");
assert.deepEqual(sent.pop(), ["instructions", "instructions", { text: "Answer in German.", was: "Be brief." }]);
assert.match(dialog.textContent, /from your next message/);
let save;
answer = () => new Promise((resolve) => { save = () => resolve({ ...base, instructions: "A" }); });
type("A");
await click("set-keep");
type("A and B");
save();
await settle();
answer = async () => ({ ...base, instructions: "A and B" });
await click("set-keep");
assert.deepEqual(sent.pop()[2], { text: "A and B", was: "A" }, "typed on while it was saved");
answer = async () => ({ ...base, instructions: "Answer in German." });
type("Answer in German.");
await click("set-keep");
type("my draft");
answer = async () => ({ ...base, instructions: "Changed in the terminal." });
await click("set-tab-tools");
await click("set-tool-shell");
await click("set-tab-instructions");
await click("set-keep");
assert.deepEqual(sent.at(-1)[2], { text: "my draft", was: "Answer in German." }, "so the server can see that it changed");
type("not saved");
dialog.close();
await settings.open();
await click("set-tab-instructions");
assert.equal(at("set-instructions").value, "Be brief.", "closing drops what was not saved");
answer = async () => ({ ...base, keys: [{ ...base.keys[0], saved: true, removable: true }] });
await click("set-tab-tools");
await click("set-tool-shell");
await click("set-tab-keys");
sent.length = 0;

// Two quick clicks are one change.
let finish;
answer = () => new Promise((resolve) => { finish = () => resolve(base); });
sent.length = 0;
at("set-drop-openai")["on click"]();
at("set-drop-openai")["on click"]();
assert.equal(sent.length, 1);
finish();
await settle();

// While a key is checked nothing else can be changed, and a late answer is shown where it belongs.
answer = async () => base;
await click("set-tab-keys");
await click("set-key-openai");
let refuse;
answer = () => new Promise((_, reject) => { refuse = () => reject(new Error("not accepted")); });
await submit("sk-2");
assert.match(dialog.textContent, /Checking and saving/);
assert.equal(at("set-value-openai"), null);
await click("set-tab-tools");
assert.equal(at("set-tool-shell").disabled, true);
refuse();
await settle();
assert.match(dialog.textContent, /not accepted/);
assert.equal(document.activeElement.id, "set-value-openai");
assert.equal(told.length, 0);
answer = () => new Promise((resolve, reject) => { finish = () => resolve(base); refuse = () => reject(new Error("not accepted")); });
await submit("sk-4");
await click("set-tab-about");
finish();
await settle();
assert.equal(document.activeElement.id, "set-tab-about", "the focus stays with a user who went on");
await click("set-tab-keys");
await click("set-key-openai");
await submit("sk-3");
dialog.close();
refuse();
await settle();
assert.deepEqual(told, ["not accepted"], "a closed dialog does not swallow it");
await settings.open();
await click("set-tab-tools");
assert.equal(at("set-tool-shell").disabled, false);
console.log("settings checks passed");
