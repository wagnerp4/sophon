// Checks Sophon at work in the Map view: which files count, the words, and that the view goes along.
import assert from "node:assert/strict";
import { createMap } from "../../src/cli/serve/static/js/map.js";
import { applyRecord, emptyView } from "../../src/cli/serve/static/js/model.js";
import { inProject, workFacts, workOf, workSummary } from "../../src/cli/serve/static/js/work.js";
import { fakePage, settle } from "./fake_page.mjs";

const ROOT = "/work/demo";
const tool = (name, path, status = "done", more = {}) => ({ kind: "tool", name, args: { path }, status, ...more });

// Paths.
for (const [path, seen] of [
  ["/work/demo/a/b.py", "a/b.py"], ["./a//b.py", "a/b.py"], ["a/../b.py", "b.py"], ["../x.py", "../x.py"],
  ["/work/demolition/a.py", "/work/demolition/a.py"], ["/etc/hosts", "/etc/hosts"], ["/work/demo/../x", "/work/demo/../x"],
]) assert.equal(inProject(path, ROOT), seen, path);

// What counts. The one used last comes first.
const items = [
  { kind: "user", text: "hi" }, tool("read_file", "a.py"), tool("editor_read", `${ROOT}/a.py`), tool("write_file", "b.py"),
  tool("editor_propose_edit", "c.py", "done", { result: "proposed: x" }), tool("editor_propose_edit", "c.py", "done", { result: "applied: x" }),
  tool("shell_cd", "src"), tool("read_file", 5), tool("read_file", ""), { kind: "tool", name: "tool call", args: {}, status: "queued" },
  tool("write_file", "d.py", "refused"), tool("read_file", "a.py", "running"),
];
const work = workOf({ items, running: true, root: ROOT });
assert.deepEqual(work.map((file) => file.path), ["a.py", "d.py", "c.py", "b.py"]);
assert.deepEqual(workFacts(work[0]), ["Sophon is reading it now", "Read 2 times"]);
assert.deepEqual(workFacts(work[1]), ["Not done once"]);
assert.deepEqual(workFacts(work[2]), ["Edited once", "An edit was proposed once"]);
assert.equal(workOf({ items, running: false, root: ROOT })[0].now, "", "a call that was cut off is not in use");
const said = (more, running = true) => workSummary(workOf({ items: more, running, root: ROOT }), { items: more, running });
assert.equal(said(items), "Reading a.py. 1 file read, 2 files edited.");
assert.equal(said(items, false), "1 file read, 2 files edited.");
assert.equal(said([]), "Thinking. No file read or edited yet.");
assert.match(said([tool("shell_exec", "x", "running")]), /^Running a command\./);
assert.match(said([tool("write_file", "x\u202e", "running")]), /^Editing x\\u202e\./);
assert.match(said([...items, { kind: "approval", state: "pending" }]), /^Sophon needs your answer/);

// The view, fed by the events of a chat.
const { page } = fakePage();
const fills = new Set();
let color = "";
let arcs = 0;
const pen = new Proxy({}, { get: (_t, name) => (name === "measureText" ? () => ({ width: 1 }) : name === "fill" ? () => fills.add(color) : name === "arc" ? () => { arcs += 1; } : () => {}), set: (_t, name, value) => { if (name === "fillStyle") color = value; return true; } });
let view = Object.assign(emptyView(), { id: "one" });
let question = "";
let asked = [];
const map = createMap({
  get: (path) => new Promise((resolve) => asked.push({ path, resolve })), ask: (text) => { question = text; }, open() {}, report: assert.fail,
  chat: () => ({ id: view.id, items: view.items, running: view.running, root: "/work/demo/src" }),
});
map.start();
Object.assign(page["map-canvas"], { clientWidth: 900, clientHeight: 600, getContext: () => pen });
globalThis.devicePixelRatio = 1;
globalThis.getComputedStyle = () => ({ fontFamily: "x" });
document.getElementById("map-look").dataset = {};
const text = (id) => page[id].textContent.replaceAll("\u200e", "");
const click = (id) => page[id]["on click"]();
const rows = () => [...page["map-files"].children].filter((row) => row.file);
const headings = () => page["map-files"].children.filter((item) => item.className === "heading").map((item) => item.textContent);
let seq = 0;
const add = (type, data, span) => { applyRecord(view, { seq: (seq += 1), type, span_id: span, data }); fills.clear(); arcs = 0; map.follow(); };
const city = { name: "demo", folder: "src", since: "x", cut: false, files: [["app/a.py", 500, 28, 1, false], ["base/b.py", 500, 5, 1, false], ["base/c.py", 500, 5, 1, false], ["app/c.py", 500, 5, 1, false]] };

map.show(ROOT);
map.follow(); // nothing is open
asked.pop().resolve(city);
await settle();
assert.equal(page["map-work"].hidden, false);
click("map-work");
assert.equal(map.isFollowing(), true);
assert.deepEqual([page["map-back"].hidden, page["map-work"].hidden, page["map-by-work-now"].hidden, page["map-look"].hidden, page["map-card"].hidden], [false, true, false, false, true]);
assert.match(text("map-files"), /as soon as/);

add("turn.start", {});
add("tool.start", { name: "read_file", arguments: { path: "app/a.py" } }, "t1");
assert.match(text("map-sum"), /^Reading app\/a\.py\./);
assert.deepEqual(headings(), ["Now (1)"]);
assert.ok(fills.has("#f3c969") && !fills.has("#4f7fd6"));
rows()[0].firstChild.focus();
page["map-files"].scrollTop = 30;
add("tool.call", { name: "read_file", status: "done", result: "x" }, "t1");
assert.ok(fills.has("#4f7fd6"));
assert.deepEqual([document.activeElement, page["map-files"].scrollTop], [rows()[0].firstChild, 30], "the list keeps the focus and its place");
add("tool.start", { name: "write_file", arguments: { path: "b.py" } }, "t2"); // only one file ends like that
add("tool.call", { name: "write_file", status: "done", result: "ok" }, "t2");
add("tool.start", { name: "read_file", arguments: { path: "c.py" } }, "t3"); // two do
add("tool.call", { name: "read_file", status: "done", result: "x" }, "t3");
assert.deepEqual(rows().map((row) => row.file), ["base/b.py", "c.py", "app/a.py"]);
assert.match(rows()[1].firstChild.title, /not in the city/);
const before = page["map-files"].children[0];
add("model.partial", { text: "words" });
assert.equal(page["map-files"].children[0], before, "words of a reply draw nothing anew");
rows()[0].firstChild["on click"]();
assert.ok(fills.has("#eb6834") && arcs === 1, "one step, from a.py to b.py");
assert.deepEqual([text("map-card-name"), page["map-look"].dataset.file, page["map-inside"].hidden], ["base/b.py", "base/b.py", false]);
click("map-ask");
assert.match(question, /base\/b\.py/);

// Inside a file it waits, and is up to date when the user comes back.
click("map-inside");
assert.equal(asked.at(-1).path, "inside?path=src%2Fbase%2Fb.py&source=");
asked.pop().resolve({ path: "src/base/b.py", lines: 1, parts: [], links: [], removed: [], cut: false, fits: true, unplaced: [] });
await settle();
assert.equal(text("map-back"), "← Sophon at work");
assert.equal(page["map-look"].hidden, true);
add("tool.start", { name: "read_file", arguments: { path: "app/c.py" } }, "t4");
assert.match(text("map-sum"), /^b\.py/);
assert.equal(map.leave(), true);
assert.match(text("map-sum"), /^Reading app\/c\.py/);
assert.equal(text("map-card-name"), "base/b.py");

// Another chat, then back to the city.
view = Object.assign(emptyView(), { id: "two" });
map.follow();
assert.equal(rows().length, 0);
assert.equal(page["map-card"].hidden, true);
assert.equal(map.leave(), true);
assert.deepEqual([map.isFollowing(), page["map-back"].hidden, page["map-work"].hidden, page["map-look"].hidden, page["map-by-color"].hidden], [false, true, false, true, false]);
assert.equal(map.leave(), false);

// Another project does not keep it open.
click("map-work");
map.show("/work/other");
assert.equal(map.isFollowing(), false);
