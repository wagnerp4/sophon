// Checks which words name a file, and the view of one: lines, parts, a picture, late answers.
import assert from "node:assert/strict";
import { fakePage, settle } from "./fake_page.mjs";

const { node } = fakePage();
const { fileOf } = await import("../../src/cli/serve/static/js/render.js");
const { createFileView } = await import("../../src/cli/serve/static/js/file.js");

for (const [text, path, line] of [
  ["src/cli/app.py", "src/cli/app.py", 0], ["app.py:12", "app.py", 12], ["./a/b.unknown", "./a/b.unknown", 0], ["/Users/me/a.md:3-9", "/Users/me/a.md", 3],
  ["src/a.js:4:7", "src/a.js", 4], [".github/workflows/ci.yml", ".github/workflows/ci.yml", 0], ["../up.py", "../up.py", 0],
]) assert.deepEqual(fileOf(text), { path, line }, text);
for (const text of ["", "os.path", "console.log", "a b/c.py", "https://example.com/a.html", "example.com", "x = 1", "1.5", "src/cli", "<b>.py", "a".repeat(500) + ".py", "e.g."]) assert.equal(fileOf(text), null, text);

const dialog = Object.assign(node("dialog"), { open: false, showModal() { this.open = true; }, close() { this.open = false; } });
const make = globalThis.document.createElement;
globalThis.document.createElement = (tag) => Object.assign(make(tag), { remove() { const box = dialog.children[1] || body; box.children = box.children.filter((item) => item !== this); }, querySelector: () => null });
let body = null;
const asked = [];
const said = [];
const mentioned = [];
let answer = async () => {};
const view = createFileView({ dialog, get: (...what) => { asked.push(what); return answer(...what); }, mention: (path) => mentioned.push(path), report: (error) => said.push(error.message) });
const lines = () => dialog.children[1].children[0].children.map((item) => [item.className, item.textContent]);

answer = async () => ({ path: "a.py", kind: "text", text: "one\n\n<b>\n", line: 1, lines: 3, next: null });
await view.open("a.py", 2);
assert.equal(dialog.open, true);
assert.equal(dialog.children[0].textContent, "a.py");
assert.deepEqual(lines(), [["number", "1"], ["line", "one"], ["number here", "2"], ["line here", " "], ["number", "3"], ["line", "<b>"]]);
dialog.children[2].children[0]["on click"]();
assert.deepEqual([mentioned, dialog.open], [["a.py"], false]);

answer = async () => ({ path: "red.png", kind: "image", picture: "AAAA", next: null });
await view.open("red.png");
assert.deepEqual([dialog.children[1].children[0].src, dialog.children[1].children[0].alt], ["data:image/jpeg;base64,AAAA", "red.png"]);

answer = async (path, part) => ({ path, kind: "document", text: `page ${part}`, next: part === 1 ? 4 : null });
await view.open("a.pdf");
asked.length = 0;
await dialog.children[1].children[1]["on click"]();
assert.deepEqual([asked, dialog.children[1].children.map((item) => item.textContent)], [[["a.pdf", 4]], ["page 1", "page 4"]]);

dialog.close();
answer = async () => { throw new Error("not here"); };
await view.open("gone.py");
assert.deepEqual([said.splice(0), dialog.open], [["not here"], false]);

// Two clicks: the last one counts, whichever answer comes first.
const waiting = [];
answer = (path) => new Promise((done) => waiting.push(() => done({ path, kind: "document", text: path, next: null })));
view.open("slow.pdf");
view.open("fast.pdf");
waiting[1]();
await settle();
waiting[0]();
await settle();
assert.equal(dialog.children[0].textContent, "fast.pdf");
console.log("file OK");
