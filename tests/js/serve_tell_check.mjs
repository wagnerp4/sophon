// Checks when the user is told that a chat is ready or waits for an answer.
import assert from "node:assert/strict";
import { createNews, createTeller } from "../../src/cli/serve/static/js/tell.js";

let away = true;
const held = new Set();
const unsent = new Set();
const shown = [];
const teller = createTeller({ away: () => away, holds: (id) => held.has(id), stuck: (id) => unsent.has(id), show: (...what) => shown.push(what) });
const chat = (id, state = "", turns = 1) => ({ id, title: `Chat ${id}`, turns, running: state !== "", asking: state.startsWith("asking"), question: state.startsWith("asking") ? state : "" });
const seen = (...chats) => { shown.length = 0; teller.seen(chats); return shown.slice(); };

assert.deepEqual(seen(chat("a", "asking"), chat("b", "running")), [], "what was so before is no news");
assert.deepEqual(seen(chat("a", "asking"), chat("b")), [[1, '"Chat b" has finished.']]);
assert.deepEqual(seen(chat("a", "asking"), chat("b")), [], "said once");
assert.deepEqual(seen(chat("a", "running"), chat("b")), []);
assert.deepEqual(seen(chat("a", "asking"), chat("b")), [[2, '"Chat a" needs your answer.']]);
assert.deepEqual(seen(chat("a", "running"), chat("b")), [[1, ""]], "answered elsewhere: one less, and no news");
assert.deepEqual(seen(chat("a", "running")), [[0, ""]], "a deleted chat wants nothing");
assert.deepEqual(seen(chat("a")), [[1, '"Chat a" has finished.']]);
shown.length = 0;
teller.back();
teller.back();
assert.deepEqual(shown, [[0, ""]]);

seen(chat("a", "running"));
held.add("a");
assert.deepEqual(seen(chat("a")), [], "a message that waited goes next");
held.clear();
seen(chat("a", "running"));
away = false;
assert.deepEqual(seen(chat("a")), [], "the user sees it");
away = true;
assert.deepEqual(seen(chat("a")), [], "and is not told later");

assert.deepEqual(seen(chat("a", "", 2)), [[1, '"Chat a" has finished.']], "a turn that no list saw running");
assert.deepEqual(seen(chat("a", "", 2)), []);
seen(chat("a", "running", 3));
held.add("a");
assert.deepEqual(seen(chat("a", "", 3)), []);
held.clear();
unsent.add("a");
assert.deepEqual(seen(chat("a", "", 3)), [[1, '"Chat a" has finished.']], "the message that waited could not be sent");
assert.deepEqual(seen(chat("a", "", 3)), [], "said once");

// How it is shown: in a browser one message, which goes when the user is back.
const messages = [];
globalThis.document = { title: "" };
globalThis.Notification = class {
  static permission = "granted";
  constructor(title, options) {
    messages.push(this);
    Object.assign(this, options, { open: true });
  }
  addEventListener() {}
  close() { this.open = false; }
};
const inBrowser = createNews({ inApp: false, post: () => assert.fail("no app here") });
inBrowser(1, "one");
inBrowser(2, "two");
assert.deepEqual(messages.map((item) => [item.body, item.tag, item.renotify]), [["one", "sophon", true], ["two", "sophon", true]]);
assert.equal(document.title, "(2) Sophon");
inBrowser(0, "");
assert.equal(document.title, "Sophon");
assert.equal(messages[1].open, false);
Notification.permission = "denied";
inBrowser(1, "three");
assert.equal(messages.length, 2);

// The app hears them in order, also when one is slow or fails.
const heard = [];
const inWindow = createNews({
  inApp: true,
  post: async (body) => {
    await new Promise((done) => setTimeout(done, body.count ? 20 : 0));
    heard.push([body.count, body.news]);
    if (body.count === 1) throw new Error("gone");
  },
});
inWindow(1, "one");
inWindow(0, "");
await new Promise((done) => setTimeout(done, 60));
assert.deepEqual(heard, [[1, true], [0, false]]);
assert.equal(messages.length, 2);

away = false;
seen(chat("b", "asking 1"));
away = true;
assert.deepEqual(seen(chat("b", "asking 1")), [], "the user saw it");
assert.deepEqual(seen(chat("b", "asking 2")), [[1, '"Chat b" needs your answer.']], "the next question came between two lists");
assert.deepEqual(seen(chat("b", "asking 2")), []);
console.log("tell OK");
