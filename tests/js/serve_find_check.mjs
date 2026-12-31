// Checks the search field: what it asks, what it shows, and that an old answer does not come back.
import assert from "node:assert/strict";
import { fakePage, settle } from "./fake_page.mjs";

const { node } = fakePage();
const { createFind, marked } = await import("../../src/cli/serve/static/js/find.js");

const texts = (nodes) => nodes.map((item) => [item.tag, item.textContent]);
assert.deepEqual(texts(marked("Fix the Login (page)", "login (PAGE)")), [["span", "Fix the "], ["mark", "Login"], ["span", " "], ["mark", "(page)"]]);
assert.deepEqual(texts(marked("<b>x</b>", "b")).filter(([tag]) => tag === "mark").length, 2, "text, never markup");
assert.deepEqual(texts(marked("a", " ")), [["span", "a"]]);

const field = Object.assign(node("input"), { value: "" });
const list = Object.assign(node("ul"), { hidden: true });
const chats = node("ul");
const asked = [];
const opened = [];
const said = [];
const timers = [];
globalThis.setTimeout = (run) => timers.push(run);
globalThis.clearTimeout = () => { timers.length = 0; };
let answer = async () => ({ chats: [], cut: false });
createFind({ field, list, chats, ask: (words) => { asked.push(words); return answer(words); }, open: (...what) => opened.push(what), report: (error) => said.push(error.message) });
const type = async (text) => { field.value = text; field["on input"](); timers.splice(0).forEach((run) => run()); await settle(); };
const press = (key) => { let stopped = false; field["on keydown"]({ key, preventDefault() {}, stopPropagation() { stopped = true; } }); return stopped; };

await type("a");
assert.deepEqual([asked, list.hidden, chats.hidden], [[], true, false]);
await type(" door ");
assert.deepEqual([asked.splice(0), list.hidden, chats.hidden, list.textContent], [["door"], false, true, "Nothing found."]);
const chat = { id: "one", title: "The door", count: 3, message: { seq: 7, who: "you", text: "a red door" } };
answer = async () => ({ chats: [chat, { id: "two", title: "Door two", count: 0, message: null }], cut: true });
await type("door");
assert.deepEqual(list.children.map((row) => row.textContent), ["The doorYou: a red doorand 2 more in this chat", "Door two", "There may be more. Use more words to find it."]);
list.querySelector("button").click = () => opened.push("clicked");
press("Enter");
assert.deepEqual(opened.splice(0), ["clicked"]);
list.querySelector("button")["on click"]();
list.children[1].querySelector("button")["on click"]();
assert.deepEqual(opened, [["one", 7], ["two", undefined]]);

// An answer that comes after the field was emptied or changed is not shown.
let done;
answer = () => new Promise((resolve) => { done = resolve; });
await type("slow");
assert.equal(press("Escape"), true, "it does not stop the turn");
done({ chats: [chat], cut: false });
await settle();
assert.deepEqual([field.value, list.hidden, chats.hidden, list.children.length], ["", true, false, 0]);
answer = async () => { throw new Error("gone"); };
await type("door");
assert.deepEqual([said, list.hidden], [["gone"], true]);
console.log("find OK");
