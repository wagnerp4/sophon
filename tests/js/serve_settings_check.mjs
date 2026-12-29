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
  send: "enter", key_file: "/k/.env", settings_file: "/s.json", version: "1", said: "",
  tools: [{ id: "shell", name: "Commands", about: "Run.", on: false, needs: "" }, { id: "github", name: "GitHub", about: "Read.", on: true, needs: "Needs a key." }],
  keys: [{ id: "openai", name: "OpenAI", page: "https://x.example/keys", saved: false, removable: false, outside: "" }],
};
const sent = [];
const seen = [];
let answer = async () => base;
const settings = createSettings({
  dialog, onMac: true,
  load: async () => base,
  save: (...change) => { sent.push(change); return answer(); },
  changed: (data) => seen.push(data.send),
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

// Two quick clicks are one change.
let finish;
answer = () => new Promise((resolve) => { finish = () => resolve(base); });
sent.length = 0;
at("set-drop-openai")["on click"]();
at("set-drop-openai")["on click"]();
assert.equal(sent.length, 1);
finish();
await settle();
console.log("settings checks passed");
