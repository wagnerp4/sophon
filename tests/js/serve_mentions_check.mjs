// Checks the @name suggestions: which word counts, late answers, choosing, and which keys are taken.
import assert from "node:assert/strict";
import { fakePage } from "./fake_page.mjs";

const { node } = fakePage();
const { createMentions, nameAt } = await import("../../src/cli/serve/static/js/mentions.js");

assert.deepEqual(nameAt("see @src/a and", 10), { start: 5, end: 10, part: "src/a" });
assert.deepEqual(nameAt("see @src/a", 7), { start: 5, end: 10, part: "sr" }, "the rest of the word is replaced too");
assert.deepEqual(nameAt("(@", 2), { start: 2, end: 2, part: "" });
for (const [text, caret] of [["mail me@home", 12], ["a/@b", 4], ["@a b", 4], ["none", 4], ["@@a", 3], ["ü@foo", 5]]) assert.equal(nameAt(text, caret), null, text);

const field = Object.assign(node("textarea"), {
  value: "", selectionStart: 0, selectionEnd: 0,
  removeAttribute(name) { delete this.attributes[name]; },
  setSelectionRange(a, b) { this.selectionStart = a; this.selectionEnd = b; },
});
const box = Object.assign(node("ul"), { hidden: true });
const asked = [];
const told = [];
let changes = 0;
let takes = true;
let answer = async () => ["src/app.py", "app.md"];
const mentions = createMentions({ field, box, find: (part) => { asked.push(part); return answer(part); }, takes: () => takes, changed: () => { changes += 1; }, tell: (text) => told.push(text) });
const pause = () => new Promise((resolve) => setTimeout(resolve, 110));
const type = async (text, caret = text.length) => { field.value = text; field.setSelectionRange(caret, caret); field["on input"](); await pause(); };
const press = (key, more = {}) => { const event = { key, prevented: 0, stopped: 0, preventDefault() { this.prevented += 1; }, stopPropagation() { this.stopped += 1; }, ...more }; event.taken = mentions.key(event); return event; };

await type("look at @app please", 12);
assert.deepEqual([box.hidden, asked, told.at(-1).slice(0, 7)], [false, ["app"], "2 files"]);
assert.deepEqual(box.children.map((row) => [row.children[0].textContent, row.children[1].textContent, row.attributes["aria-selected"]]), [["app.py", "src/", "true"], ["app.md", "", "false"]]);
assert.equal(field.attributes["aria-activedescendant"], "mention-0");
press("ArrowDown");
assert.equal(field.attributes["aria-activedescendant"], "mention-1");
press("ArrowDown");
press("ArrowUp");
assert.equal(field.attributes["aria-activedescendant"], "mention-1", "it goes round");
for (const more of [{ isComposing: true }, { shiftKey: true }, { metaKey: true }]) assert.equal(press("Enter", more).taken, false);
assert.equal(press("a").taken, false);
const enter = press("Enter");
assert.deepEqual([enter.taken, enter.prevented, field.value, field.selectionStart, box.hidden, changes], [true, 1, "look at @app.md please", 16, true, 1]);
assert.equal("aria-activedescendant" in field.attributes, false);
assert.equal(press("Enter").taken, false, "now it sends");

await type("@app");
press("Tab");
assert.deepEqual([field.value, field.selectionStart], ["@src/app.py ", 12]);
await type("@app");
box.children[1]["on mousedown"]({ preventDefault() {} });
assert.equal(field.value, "@app.md ");

await type("@ap\nsecond", 3);
press("Enter");
assert.deepEqual([field.value, field.selectionStart], ["@src/app.py\nsecond", 11]);
await type("read @app");
field.value = "read @app.md"; // typed on; no new answer yet
field.setSelectionRange(12, 12);
assert.deepEqual([press("Enter").taken, field.value, box.hidden], [false, "read @app.md", true], "an old list changes nothing");
await type("@app");
field.value = "@appl";
field.setSelectionRange(5, 5);
const tab = press("Tab");
assert.deepEqual([tab.taken, tab.prevented, field.value], [true, 1, "@appl"], "Tab stays in the message box");
await pause();
field.value = "@apple";
field.setSelectionRange(6, 6);
const old = press("Escape");
await pause();
assert.deepEqual([old.taken, old.stopped, box.hidden], [true, 1, true], "Esc closes an old list and stops no reply");
await type("");
await type("@a1 and @b");
field.setSelectionRange(3, 3); // with the arrow keys
assert.deepEqual([press("Enter").taken, field.value], [false, "@a1 and @b"]);
await pause();
await type("@app");
const escape = press("Escape");
assert.deepEqual([escape.taken, escape.stopped, box.hidden], [true, 1, true], "it must not stop the reply");
assert.equal(press("Escape").taken, false);
await type("@appl");
assert.equal(box.hidden, true, "it stays closed for this name");
await type("@appl and @b");
assert.equal(box.hidden, false, "and opens for the next");
await type("");
await type("@appl");
assert.equal(box.hidden, false, "a new message starts afresh");
await type("no name");
assert.equal(box.hidden, true);

await type("@app.md");
answer = async () => ["app.md"];
await type("@app.md");
assert.equal(box.hidden, true, "the whole name is there");
answer = async () => ["app.md", "app.md.bak"];
await type("@app.md");
assert.deepEqual([box.hidden, press("Enter").taken, box.hidden], [false, false, true], "Enter sends a name that is written out");
answer = async () => { throw new Error("offline"); };
await type("@x");
assert.equal(box.hidden, true);

let late;
answer = () => new Promise((resolve) => { late = resolve; });
await type("@app");
field.value = "";
field.setSelectionRange(0, 0);
late(["app.md"]);
await pause();
assert.equal(box.hidden, true, "the message was sent before the answer came");
await type("@app");
field["on blur"]();
late(["app.md"]);
await pause();
assert.equal(box.hidden, true);
const before = asked.length;
for (const text of ["@a", "@ab", "@abc"]) { field.value = text; field.setSelectionRange(text.length, text.length); field["on input"](); }
await pause();
assert.deepEqual(asked.slice(before), ["abc"], "one question for fast typing");
late([]);
takes = false;
await type("@app");
assert.equal(asked.length, before + 1, "not in a review");
