// Checks when the user is told that a chat is ready or waits for an answer.
import assert from "node:assert/strict";
import { createTeller } from "../../src/cli/serve/static/js/tell.js";

let away = true;
const held = new Set();
const shown = [];
const teller = createTeller({ away: () => away, holds: (id) => held.has(id), show: (...what) => shown.push(what) });
const chat = (id, state = "") => ({ id, title: `Chat ${id}`, running: state !== "", asking: state === "asking" });
const seen = (...chats) => { shown.length = 0; teller.seen(chats); return shown.slice(); };

assert.deepEqual(seen(chat("a", "asking"), chat("b", "running")), [], "what was so before is no news");
assert.deepEqual(seen(chat("a", "asking"), chat("b")), [[1, '"Chat b" is ready.']]);
assert.deepEqual(seen(chat("a", "asking"), chat("b")), [], "said once");
assert.deepEqual(seen(chat("a", "running"), chat("b")), []);
assert.deepEqual(seen(chat("a", "asking"), chat("b")), [[2, '"Chat a" needs your answer.']]);
assert.deepEqual(seen(chat("a", "running"), chat("b")), [[1, ""]], "answered elsewhere: one less, and no news");
assert.deepEqual(seen(chat("a", "running")), [[0, ""]], "a deleted chat wants nothing");
assert.deepEqual(seen(chat("a")), [[1, '"Chat a" is ready.']]);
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
console.log("tell OK");
