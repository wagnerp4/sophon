// Checks what the Map view shows about what a change can break: the words, the list, the colors
// and the lines.
import assert from "node:assert/strict";
import { caveats, plainPath, reasons, sorted, useQuestion, usesSummary } from "../../src/cli/serve/static/js/impact.js";
import { createMap } from "../../src/cli/serve/static/js/map.js";
import { fakePage, settle } from "./fake_page.mjs";

const use = (path, calls, test = false) => ({ path, test, calls, total: calls.length });
const call = (who, what, path, sure = true, removed = false) => [who, what, path, sure, removed];
const none = { touched: 1, uses: [], far: [], untested: [], unplaced: [], cut: false };

// Words: sure or not, removed, code outside functions, hidden characters, and never too many.
assert.deepEqual(reasons(use("b.py", [call("run", "load", "a.py"), call("", "a\u202eb", "a.py", false, true), call("r\u202en", "x", "a.py")])), ["run uses load", "The file may use a\\u202eb, which is removed", "r\\u202en uses x"]);
assert.deepEqual(reasons(use("b.py", Array.from({ length: 5 }, (_, at) => call(`f${at}`, "g", "a.py")))).slice(2), ["f2 uses g", "and 2 more"]);
assert.equal(reasons(use("b.py", Array.from({ length: 3 }, () => call("f", "g", "a.py")))).length, 3);

const mixed = { ...none, uses: [use("b.py", [call("f", "g", "a.py")]), use("t.py", [call("f", "g", "a.py")], true), use("a.py", [call("f", "g", "a.py")]), use("old.py", [call("f", "g", "a.py")], true)] };
const touched = new Set(["a.py", "old.py", ""]);
const paths = (part) => part.map((item) => item.path);
const parts = sorted(mixed, touched);
assert.deepEqual([paths(parts.code), paths(parts.tests), paths(parts.inside)], [["b.py"], ["t.py"], ["a.py", "old.py"]]);

assert.equal(usesSummary(null, touched), "Looking for what uses it…");
assert.equal(usesSummary({ error: "x" }, touched), "What uses it could not be read.");
assert.equal(usesSummary(none, touched), "Nothing found that uses it.");
assert.equal(usesSummary({ ...none, touched: 0 }, touched), "No Python code changed that others could use.");
assert.equal(usesSummary({ ...none, uses: mixed.uses.slice(2) }, touched), "Found uses only in the changed files.");
assert.equal(usesSummary({ ...none, touched: 0, unplaced: ["a.py"] }, touched), "The changed code could not be followed here.");
assert.equal(usesSummary({ ...none, cut: true }, touched), "Nothing found that uses it. Not everything was followed.");
assert.equal(usesSummary({ ...mixed, unplaced: ["x"] }, touched), "1 file and 1 test file use it. Not everything was followed.");
assert.equal(reasons({ ...mixed.uses[0], total: 1203 }).at(-1), "and 1,200 more");
assert.match(useQuestion(use("b.py", [call("f", "g", "a.py", true, true)]), "pr:7"), /^Pull request #7 removes g in a\.py/);
assert.equal(usesSummary(mixed, touched), "1 file and 1 test file use it.");
assert.equal(usesSummary({ ...none, uses: mixed.uses.slice(0, 1) }, touched), "1 file uses it.");
assert.equal(usesSummary({ ...none, uses: mixed.uses.slice(1, 2) }, touched), "1 test file uses it.");

assert.deepEqual(caveats(none), ["Only Python is followed, and some calls through objects are missed."]);
assert.deepEqual(caveats({ error: "no\u202e" }), ["no\\u202e"]);
assert.match(caveats({ ...none, cut: true, unplaced: ["a", "b", "c", "d", "e\u202e", "f"] }).join("|"), /: a, b, c, d, e\\u202e, …\|There is more/);
assert.match(caveats({ ...none, unplaced: ["a"] })[0], /: a$/);

// The question names both places, says how sure it is, and attaches no file.
assert.equal(useQuestion(use("b.py", [call("run", "load", "a.py")]), "pr:7"), "Pull request #7 touches load in a.py, and run in b.py uses it. Look at the change and at both places, and say whether it can break there.");
assert.match(useQuestion(use("b.py", [call("", "load", "a.py", false)]), "branch"), /^This branch touches load in a\.py, and b\.py may use it\./);
assert.match(useQuestion(use("b.py", [call("", "load", "a.py")]), "changes"), /^My uncommitted change touches/);
assert.doesNotMatch(useQuestion(use("@b.py", [call("f", "g", "x @.env\n@y")]), "changes"), /(?<![A-Za-z0-9_/\\])@|\n/);
assert.equal(plainPath("lib/@scope/x.py"), "lib/@scope/x.py");

// The view.
const { page } = fakePage();
const asked = [];
const opened = [];
let question = "";
const map = createMap({ get: (path) => new Promise((resolve, reject) => asked.push({ path, resolve, reject })), ask: (text) => { question = text; }, open: (...given) => opened.push(given), report: (error) => assert.fail(error.message) });
const fills = new Set();
const lines = [];
const names = [];
const spots = new Map();
const at = {};
const pen = new Proxy({}, {
  get: (_t, name) => ({ measureText: () => ({ width: 1 }), fillText: (text, x, y) => { names.push(text); spots.set(text, [x, y]); }, fill: () => fills.add(at.fillStyle), moveTo: (...spot) => { at.start = spot; }, quadraticCurveTo: (_x, _y, ...end) => lines.push([at.start, end, at.lineWidth]) })[name] || (() => {}),
  set: (_t, name, value) => { at[name] = value; return true; },
});
map.start();
Object.assign(page["map-canvas"], { clientWidth: 900, clientHeight: 600, getContext: () => pen });
globalThis.devicePixelRatio = 1;
globalThis.getComputedStyle = () => ({ fontFamily: "x" });
const drawn = (act) => {
  fills.clear();
  lines.length = names.length = 0;
  act();
  return { colors: ["#eb6834", "#f3c969", "#8a7440", "#e8ebf1"].map((color) => fills.has(color)), lines: lines.length, width: lines[0]?.[2] };
};
const change = (path, old_path = "") => ({ path, old_path, added: 1, removed: 1, status: "changed", note: "", hunks: [] });
const data = { title: "#7", cut: false, files: [change("src/a.py", "src/was.py"), change("src/c.py")] };
map.show("/work/demo");
asked[0].resolve({ name: "demo", folder: "src", since: "x", cut: false, files: ["a.py", "b.py", "c.py", "far.py", "t.py", "rest.py"].map((path) => [path, 500, 5, 1, false]) });
await settle();

map.give("/work/demo", "pr:7", data);
assert.equal(asked[1].path, "impact?source=pr%3A7");
assert.match(page["map-sum"].textContent, /Looking for what uses it…$/);
assert.equal(page["map-files"].children.at(-1).textContent, "Looking for what uses it…");
const found = {
  ...none,
  uses: [
    use("src/b.py", [call("run", "load", "src/was.py"), call("run", "gone", "src/was.py", true, true), call("go", "save", "src/c.py")]),
    use("src/t.py", [call("test_load", "load", "src/a.py", false)], true),
    use("src/c.py", [call("stay", "load", "src/a.py")]),
    use("lib/away.py", [call("x", "load", "src/a.py")]),
  ],
  far: ["src/far.py", "src/c.py", "nowhere.py"],
  untested: [["src/was.py", "load"], ["src/c.py", "save"], ["not/in/the/change.py", "x"]],
};
fills.clear();
lines.length = 0;
asked[1].resolve(found);
await settle();
// One line for each pair of files: b to a (also by its old name), b to c, t to a.
assert.deepEqual([...["#eb6834", "#f3c969", "#8a7440"].map((color) => fills.has(color)), lines.length], [true, true, true, 3]);
assert.ok(names.includes("b.py") && !names.includes("t.py"), "users are named, tests are not");
assert.match(page["map-sum"].textContent, /2 files and 1 test file use it\.$/);
const rows = page["map-files"].children;
const row = (start) => rows.find((item) => item.textContent.replaceAll("\u200e", "").startsWith(start));
assert.deepEqual(rows.filter((item) => item.className === "heading").map((item) => item.textContent), ["Uses what changed (2)", "Tests that use it (1)", "Unchanged code in changed files (1)", "Changed, and no test found (2)"]);

// Pointing at a file or choosing it leaves its own lines, and the card says why it is lit.
assert.deepEqual([drawn(() => row("src/t.py").firstChild["on focus"]()).lines, drawn(() => row("src/t.py").firstChild["on blur"]()).lines], [1, 3]);
assert.equal(drawn(() => row("src/a.py").firstChild["on focus"]()).lines, 2);
row("src/a.py").firstChild["on blur"]();
assert.deepEqual(drawn(() => row("src/b.py").firstChild["on click"]()), { colors: [true, true, true, false], lines: 2, width: 1.8 });
assert.equal(page["map-card-facts"].children.at(-1).textContent, "go uses save");
assert.equal(page["map-ask"].textContent, "Ask if the change breaks it");
page["map-ask"]["on click"]();
assert.match(question, /^Pull request #7 touches load in src\/was\.py, and run in src\/b\.py uses it/);
row("lib/away.py").firstChild["on click"]();
assert.equal(page["map-card-facts"].children[0].textContent, "Not in the city");
page["map-ask"]["on click"]();
assert.match(question, /x in lib\/away\.py uses it/);
// Rows about the changed files themselves open the diff.
for (const item of rows.slice(-3, -1)) item.firstChild["on click"]();
assert.deepEqual(opened, [["pr:7", data, 0], ["pr:7", data, 1]]);
// The pointer on a lit file says why it is lit.
const tips = new Set();
Object.assign(document.getElementById("map-tip"), { offsetWidth: 10, offsetHeight: 10 });
for (let x = 0; x < 900; x += 10) {
  for (let y = 0; y < 600; y += 10) {
    page["map-canvas"]["on pointermove"]({ offsetX: x, offsetY: y });
    if (!page["map-tip"].hidden) tips.add(page["map-tip"].children.map((item) => item.textContent).filter((_text, place) => place !== 1).join("|"));
  }
}
assert.deepEqual([...tips].sort(), ["a.py|+1 −1. Click for the diff.", "b.py|run uses load|run uses gone, which is removed|go uses save", "c.py|+1 −1. Click for the diff.", "far.py|Uses a file that uses what changed.", "rest.py", "t.py|test_load may use load"]);

// A chosen file outside the city stays itself when the city is read again, also next to a file of
// the same name, and goes when nothing says any more that it uses the change.
const city = (names) => ({ name: "demo", folder: "src", since: "x", cut: false, files: names.map((path) => [path, 500, 5, 1, false]) });
page["map-reload"]["on click"]();
asked.at(-2).resolve(city(["a.py", "b.py", "c.py", "lib/away.py"]));
asked.at(-1).resolve({ ...data });
await settle();
assert.equal(page["map-card-facts"].children[0].textContent, "Not in the city");
// Once the city has it, it is a file like the others.
page["map-reload"]["on click"]();
asked.at(-2).resolve({ ...city(["src/a.py", "src/b.py", "src/c.py", "lib/away.py"]), folder: "" });
asked.at(-1).resolve({ ...data });
await settle();
assert.deepEqual([...page["map-card-facts"].children].map((item) => item.textContent), ["500 lines, 5 commits, complexity 1", "x uses load"]);
page["map-reload"]["on click"]();
asked.at(-2).resolve(city(["a.py", "b.py", "c.py"]));
asked.at(-1).resolve({ ...data });
await settle();
asked.at(-1).resolve(found);
await settle();
page["map-files"].children.find((item) => item.textContent.includes("lib/away.py")).firstChild["on click"]();
// The very same changes keep what is shown until the new answer; others do not.
const shows = () => page["map-files"].children.some((item) => item.textContent.startsWith("Uses what changed"));
assert.deepEqual([shows(), page["map-card"].hidden], [true, false]);
map.give("/work/demo", "pr:7", { ...data, files: [change("src/a.py")] });
assert.deepEqual([shows(), page["map-card"].hidden], [false, true]);
map.give("/work/demo", "pr:8", data);
const last = asked.length - 1;
assert.match(page["map-sum"].textContent, /Looking for what uses it…$/);
asked[last - 1].resolve(found); // about #7, too late
await settle();
assert.match(page["map-sum"].textContent, /Looking for what uses it…$/);
asked[last].reject(new Error("The code could not be read."));
await settle();
assert.equal(page["map-files"].children.at(-1).textContent, "The code could not be read.");
// Nothing changed: nothing to ask. No changes: the plain city again.
map.give("/work/demo", "branch", { ...data, files: [] });
assert.equal(asked.length, last + 1);
assert.equal(page["map-files"].textContent, "Nothing changed here.");
map.give("/work/demo", "", null);
assert.equal(drawn(() => page["map-canvas"]["on keydown"]({ key: "+", preventDefault() {} })).lines, 0);

// A user behind a tower is found by the pointer, also when no changed file is in the city.
map.give("/work/demo", "pr:9", { ...data, files: [change("gone.py")] });
page["map-reload"]["on click"]();
asked.at(-2).resolve({ ...city([]), files: [["tower.py", 500, 90, 1, false], ["low.py", 500, 0, 1, false]] });
asked.at(-1).resolve({ ...data, files: [change("gone.py")] });
await settle();
asked.at(-1).resolve({ ...none, uses: [use("src/low.py", [call("f", "g", "gone.py", true, true)])] });
await settle();
for (let turn = 0; turn < 12; turn += 1) {
  for (let step = 0; step < 4; step += 1) page["map-canvas"]["on keydown"]({ key: "ArrowLeft", preventDefault() {} });
  spots.clear();
  page["map-canvas"]["on keydown"]({ key: "ArrowLeft", preventDefault() {} });
  const [x, y] = spots.get("low.py");
  page["map-canvas"]["on pointermove"]({ offsetX: x, offsetY: y + 20 });
  assert.match(page["map-tip"].textContent, /^low\.py/);
}

console.log("impact checks passed");
