// Checks editing the last message, and what the page shows once a message is taken back.
import assert from "node:assert/strict";
import { fakePage } from "./fake_page.mjs";

const { node } = fakePage();
const { createEditor } = await import("../../src/cli/serve/static/js/edit.js");
const { applyRecord, emptyView } = await import("../../src/cli/serve/static/js/model.js");
const { visibleItems } = await import("../../src/cli/serve/static/js/render.js");

const box = Object.assign(node("div"), { hidden: true });
const field = Object.assign(node("textarea"), { value: "a draft" });
const sent = [];
const said = [];
let post = async (...what) => { sent.push(what); };
const editor = createEditor({ box, field, chat: () => "one", post: (...what) => post(...what), changed: () => {}, report: (error) => said.push(error.message), tell: () => {} });
const item = { id: 7, text: "fix it", files: [] };

assert.deepEqual([editor.leave(), await editor.send(), field.value], [false, false, "a draft"], "nothing to do");
editor.begin(item);
assert.deepEqual([field.value, box.hidden, editor.on(), document.activeElement === field], ["fix it", false, true, true]);
assert.match(box.textContent, /Editing your last message.*Cancel/);
editor.begin(item); // pressed twice: the draft is still the draft
box.children[1]["on click"]();
assert.deepEqual([field.value, box.hidden, editor.on()], ["a draft", true, false]);

editor.begin({ ...item, files: [{ name: "a.png" }] });
assert.match(box.textContent, /files stay/);
field.value = "  ";
assert.equal(await editor.send(), false);
field.value = " fix it well ";
post = async () => { throw new Error("no"); };
assert.equal(await editor.send(), false);
assert.deepEqual([said.splice(0), field.value, editor.on()], [["no"], " fix it well ", true], "what was written stays");
let done;
post = (...what) => new Promise((resolve) => { sent.push(what); done = resolve; });
const first = editor.send();
assert.deepEqual([await editor.send(), editor.leave()], [false, false], "it is on its way");
done();
assert.equal(await first, true);
assert.deepEqual([sent, field.value, box.hidden], [[["one", 7, "fix it well"]], "a draft", true]);

const view = emptyView();
let seq = 0;
const add = (type, data = {}) => applyRecord(view, { seq: (seq += 1), type, ts: "", span_id: null, data });
const kinds = () => visibleItems(view).map((one) => [one.kind, one.text ?? one.status, one.last]);
add("message.user", { text: "one" });
add("model.response", { text: "1" });
add("message.user", { text: "two" });
add("turn.start");
assert.equal(visibleItems(view)[2].last, undefined, "not while it works");
add("model.response", { text: "2" });
add("run.end", { status: "completed" });
add("turn.end");
assert.deepEqual(kinds(), [["user", "one", undefined], ["assistant", "1", undefined], ["user", "two", true], ["assistant", "2", undefined], ["end", "completed", undefined]]);
add("chat.rewind", { to: 3 });
assert.deepEqual(kinds(), [["user", "one", true], ["assistant", "1", undefined]]);
add("message.user", { text: "three", written: true });
add("chat.rewind", { to: 3 });
assert.deepEqual(kinds().length, 3, "a number that is not here changes nothing");
assert.deepEqual([view.items[0].fixed, view.items[2].fixed], [false, true]);
add("message.user", { text: { text: "long", truncated: true, chars: 9 } });
assert.equal(view.items.at(-1).fixed, true);
console.log("edit OK");
