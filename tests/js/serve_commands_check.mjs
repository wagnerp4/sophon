// Checks the "/" commands of the message box: what counts as one, the list, and what a choice does.
import assert from "node:assert/strict";
import { fakePage } from "./fake_page.mjs";

const { node } = fakePage();
const { commandAt, commandOf, createCommands, restOf } = await import("../../src/cli/serve/static/js/commands.js");
const { createMentions } = await import("../../src/cli/serve/static/js/mentions.js");

assert.deepEqual(["/model", " /Model x", "/new\nmore"].map(commandOf), ["model", "model", "new"]);
assert.deepEqual(["/Users/me/a.pdf what is it", "a /model", "/", "//x"].map(commandOf), ["", "", "", ""]);
assert.equal(commandOf("/3d-print it"), "3d-print");
assert.deepEqual(["/review look hard\nat this", " /new", "/a/b c"].map(restOf), ["look hard\nat this", "", "/a/b c"]);
assert.deepEqual(commandAt("/mod", 4), { start: 1, end: 4, part: "mod" });
assert.deepEqual(commandAt("/mod x", 2), { start: 1, end: 4, part: "m" });
assert.deepEqual(commandAt("/Fix the bug", 1), { start: 1, end: 1, part: "" });
for (const [text, caret] of [["/Users/me", 3], ["a /x", 4], ["/x y", 4], ["", 0]]) assert.equal(commandAt(text, caret), null, text);

const did = [];
let skills = async () => [{ name: "tidy-model", about: "Tidies." }, { name: "map", about: "Never shown." }];
const commands = createCommands({ own: ["model", "map"].map((name) => ({ name, about: `The ${name}`, run: () => did.push(name) })), skills: () => skills() });
const names = async (part) => (await commands.find(part)).map((one) => one.name);
assert.deepEqual(await names(""), ["model", "map", "tidy-model"], "the page's own name wins");
assert.deepEqual(await names("MOD"), ["model", "tidy-model"]);
skills = async () => [{ name: "mod", about: "" }];
assert.deepEqual(await names("mod"), ["mod", "model"], "the whole name comes first");
skills = async () => [{ name: "tidy-model", about: "Tidies." }, { name: "map", about: "Never shown." }];
assert.deepEqual([commands.run("/map"), commands.run("/tidy-model all"), commands.run("map"), did.splice(0)], [true, false, false, ["map"]]);

const field = Object.assign(node("textarea"), {
  value: "", selectionStart: 0, selectionEnd: 0,
  removeAttribute(name) { delete this.attributes[name]; },
  setSelectionRange(a, b) { this.selectionStart = a; this.selectionEnd = b; },
});
const box = Object.assign(node("ul"), { hidden: true });
const files = [];
const mentions = createMentions({ field, box, find: async (part) => { files.push(part); return ["src/a.py"]; }, commands: commands.find, takes: () => true, changed: () => {}, tell: () => {} });
const pause = () => new Promise((resolve) => setTimeout(resolve, 110));
const type = async (text, caret = text.length) => { field.value = text; field.setSelectionRange(caret, caret); field["on input"](); await pause(); };
const press = (key) => mentions.key({ key, isComposing: false, preventDefault() {}, stopPropagation() {} });

await type("/mo");
assert.deepEqual(box.children.map((row) => row.children.map((part) => part.textContent)), [["/model", "The model"], ["/tidy-model", "Tidies."]]);
assert.equal(box.attributes["aria-label"], "Commands");
assert.equal(press("Enter"), true);
assert.deepEqual([field.value, did.splice(0), box.hidden], ["", ["model"], true], "a command is done at once");
await type("/model");
assert.deepEqual([press("Enter"), did.splice(0)], [true, ["model"]], "also when it is written out");
await type("/tidy");
press("Tab");
assert.deepEqual([field.value, did], ["/tidy-model ", []], "a skill waits for the rest of the message");
await type("/tidy-model");
assert.deepEqual([press("Enter"), field.value], [false, "/tidy-model"], "Enter sends a skill that is written out");
await type("/model the rest", 3);
press("Enter");
assert.deepEqual([field.value, did.splice(0)], ["the rest", ["model"]]);
await type("/Fix the bug", 1);
press("Enter");
assert.deepEqual([field.value, did.splice(0)], ["Fix the bug", ["model"]], "a slash put before a text");
await type("/Fix the bug", 1);
for (const key of ["ArrowDown", "ArrowDown", "Enter"]) press(key);
assert.deepEqual([field.value, did.splice(0)], ["/tidy-model Fix the bug", []]);
await type("/tidy-model @a");
assert.deepEqual([files, box.attributes["aria-label"]], [["a"], "Files of the project"]);
skills = async () => { throw new Error("offline"); };
await type("/m");
assert.equal(box.children.length, 2, "the page's own work without the server");
console.log("commands OK");
