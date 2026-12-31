// Checks the message that waits for the end of a reply: one for each chat, sent once, held by Stop.
import assert from "node:assert/strict";
import { fakePage, settle } from "./fake_page.mjs";

const { node } = fakePage();
const { createQueue } = await import("../../src/cli/serve/static/js/queue.js");
const { createAttachments } = await import("../../src/cli/serve/static/js/attach.js");

const box = node("div");
let chat = "one";
const busy = new Set(["one", "two"]);
const sent = [];
const edits = [];
const said = [];
let post = async (...message) => { sent.push(message); };
const later = [];
const told = [];
let fits = true;
let left = 0;
globalThis.setTimeout = (run, ms) => later.push([run, ms]);
const queue = createQueue({
  box, chat: () => chat, isBusy: (id) => busy.has(id), post: (...message) => post(...message),
  stop: (id) => { said.push(`stop ${id}`); queue.hold(id); },
  edit: (...message) => fits && Boolean(edits.push(message)),
  leave: () => { left += 1; },
  report: (error) => said.push(error.message || error), tell: (text) => told.push(text),
});
const words = () => box.children[0]?.children.map((item) => item.textContent);
const press = (name) => box.children.find((item) => item.textContent === name)["on click"]();

queue.draw();
assert.equal(box.hidden, true);
const file = { id: "f1" };
assert.equal(queue.add("one", "first", [file]), true);
assert.deepEqual([box.hidden, words()], [false, ["Next message", "first · 1 file"]]);
const [shown] = box.children;
queue.draw();
assert.equal(box.children[0], shown, "a button that is pressed stays while a reply comes in");
queue.add("one", "second", []);
assert.deepEqual(words(), ["Next message", "first\n\nsecond · 1 file"]);
assert.equal(queue.add("one", "", Array(10).fill({})), false);
assert.deepEqual(said.splice(0), ["A message can take 10 files."]);
assert.equal(queue.waits("one"), true);

// A skill counts only at the start of a message, so a message with one is not joined.
assert.equal(queue.add("one", "/tidy the readme", []), false);
assert.match(said.splice(0)[0], /goes alone/);
assert.deepEqual(words(), ["Next message", "first\n\nsecond · 1 file"]);
queue.add("three", "/tidy the readme", []);
assert.equal(queue.add("three", "thanks", []), false);
said.length = 0;
queue.forget("three");

// Another chat has its own.
chat = "two";
queue.draw();
assert.equal(box.hidden, true);
queue.add("two", "other", []);

// It goes once the chat is idle, and once only.
await queue.next("one");
assert.deepEqual(sent, [], "not while a reply is written");
busy.delete("one");
await Promise.all([queue.next("one"), queue.next("one")]);
assert.deepEqual(sent.splice(0), [["one", "first\n\nsecond", [file]]]);
assert.deepEqual([queue.all(), queue.has("one")], [["two"], false]);

// The server is a moment behind the page.
busy.delete("two");
post = async () => { throw Object.assign(new Error("busy"), { status: 409 }); };
await queue.next("two");
assert.deepEqual([later.length, later[0][1], words()[0], said], [1, 400, "Next message", []]);
await queue.next("two");
assert.equal(later.length, 1, "one timer for a message");
const waits = [];
for (let i = 0; i < 9; i += 1) {
  const [run, ms] = later.pop();
  waits.push(ms);
  run();
  await settle();
}
assert.deepEqual([waits[1], waits.at(-1)], [600, 5000], "each try waits longer");
queue.hold("two");
later.pop()[0]();
await settle();
assert.deepEqual([later.length, sent, told.at(-1)], [0, [], "Your message is kept and not sent."], "Esc keeps it also between two tries");
press("Send");
await settle();
assert.deepEqual([later.length, later[0][1], left], [1, 400, 1]);
post = async (...message) => { sent.push(message); };
later.pop()[0]();
await settle();
assert.deepEqual([sent.splice(0), box.hidden], [[["two", "other", []]], true]);

// Nothing changes a message that is on its way.
queue.add("two", "slow", []);
let done;
post = () => new Promise((resolve) => { done = resolve; });
const going = queue.next("two");
assert.deepEqual([words()[0], box.children[1].disabled], ["Sending", true]);
queue.hold("two");
press("Edit");
assert.equal(queue.add("two", "more", []), false);
done();
await going;
assert.deepEqual([queue.all(), edits], [[], []]);

// Any other error keeps it, and it is not tried again by itself.
queue.add("two", "bad", []);
post = async () => { throw new Error("too long"); };
await queue.next("two");
assert.deepEqual([said.splice(0), words()[0], queue.waits("two")], [["too long"], "Not sent", false]);
post = async (...message) => { sent.push(message); };
await queue.next("two");
assert.deepEqual(sent, []);
press("Send");
await settle();
assert.deepEqual(sent.splice(0), [["two", "bad", []]]);

// Stop holds it. "Send now" stops the reply, and it goes when the reply has ended.
busy.add("two");
queue.add("two", "a", []);
queue.hold("two");
busy.delete("two");
await queue.next("two");
assert.deepEqual([sent, words()[0]], [[], "Not sent"]);
busy.add("two");
queue.add("two", "b", []);
assert.equal(words()[0], "Next message", "more text means that it should go");
press("Send now");
assert.deepEqual([said.splice(0), sent, words()[0], told.at(-1)], [["stop two"], [], "Next message", "Your message is sent now."]);
busy.delete("two");
await queue.next("two");
assert.deepEqual(sent.splice(0), [["two", "a\n\nb", []]]);

// Edit gives it back.
busy.add("two");
queue.add("two", "again", [file]);
fits = false;
press("Edit");
assert.deepEqual([edits, queue.has("two")], [[], true], "it stays when its files do not fit");
fits = true;
press("Edit");
assert.deepEqual([edits, queue.all(), box.hidden], [[["two", "again", [file]]], [], true]);
queue.add("two", "gone", []);
queue.forget("two");
assert.equal(box.hidden, true);

// Files leave the chips with the message and come back with it.
const files = createAttachments({ box: node("ul"), chat: () => "one", send: async (_id, item) => ({ id: item.name, name: item.name, size: 3, kind: "text", readable: true }), drop: async () => {}, seesImages: () => true, takes: () => true, report: () => {}, tell: () => {}, field: { focus() {} } });
await files.add([new File(["abc"], "a"), new File(["abc"], "b"), new File([], "empty")]);
const taken = files.take("one", ["a"]);
assert.deepEqual([taken.map((one) => one.name), files.ready()], [["a"], ["b"]]);
files.giveBack("one", taken);
assert.deepEqual(files.ready(), ["a", "b"]);
assert.deepEqual([files.fits(8), files.fits(9)], [true, false]);
