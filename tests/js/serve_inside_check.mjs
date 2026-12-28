// Checks the inside of a file in the Map view: the words, the blocks, the list and the way back.
import assert from "node:assert/strict";
import { blocksOf, canOpen, insideNotes, insideSummary, label, partFacts, partQuestion, usersText } from "../../src/cli/serve/static/js/inside.js";
import { createMap } from "../../src/cli/serve/static/js/map.js";
import { fakePage, settle } from "./fake_page.mjs";

const part = (name, more = {}) => ({ name, kind: name ? "function" : "rest", line: 1, lines: 10, complexity: 1, users: 0, tests: 0, tested: true, change: "", used_by: [], ...more });
const file = (parts, more = {}) => ({ path: "src/a.py", lines: 1200, parts, links: [], removed: [], cut: false, fits: true, unplaced: [], ...more });

// Words.
assert.deepEqual(["a.py", "A.PY", "a.pyc", "a.js", ""].map(canOpen), [true, true, false, false, false]);
assert.deepEqual([part(""), part("A", { kind: "class" }), part("f\u202e")].map(label), ["Outside functions", "A (class)", "f\\u202e"]);
assert.deepEqual([[0, 0], [1, 0], [0, 2], [1200, 1]].map(([users, tests]) => usersText({ users, tests })), ["Nothing found that uses it", "Used by 1 place", "Used by 2 tests", "Used by 1,200 places and 1 test"]);
assert.deepEqual(partFacts(part("f", { change: "new", line: 1500, tested: false })), ["New in this change", "Line 1,500, 10 lines, complexity 1", "Nothing found that uses it", "No test found that leads to it"]);
assert.deepEqual(partFacts(part("f", { change: "changed", tested: null })).length, 3);
assert.equal(insideSummary(file([part("f"), part("A", { kind: "class" }), part("")])), "a.py: 1,200 lines, 1 function.");
assert.equal(insideSummary(file([part("f", { change: "new" }), part("g", { change: "changed" })], { removed: ["x", "y"] })), "a.py: 1,200 lines, 2 functions. 1 new, 1 changed, 2 removed.");
for (const more of [{ cut: true }, { fits: false }, { unplaced: ["b.py"] }]) {
  assert.match(insideSummary(file([], more)), /Not everything was followed\.$/);
  assert.equal(insideNotes(file([], more)).length, 2);
}
assert.match(insideNotes(file([], { unplaced: ["a", "b", "c", "d", "e\u202e", "f"] }))[0], /: a, b, c, d, e\\u202e, …$/);
assert.equal(insideNotes(file([])).length, 1);

// Questions name the code, attach no file, and say more when no test or a change is known.
assert.equal(partQuestion(part("A.f"), "src/a.py", ""), "Read A.f in src/a.py and explain what it does and what makes it risky to change.");
assert.match(partQuestion(part("f", { tested: false }), "a.py", ""), /worth testing first\.$/);
assert.match(partQuestion(part(""), "a.py", ""), /^Read the code outside functions in a\.py/);
const used_by = [["b.py", "run", true], ["@c.py", "", true], ["d.py", "x", true], ["e.py", "y", true]];
assert.equal(partQuestion(part("f", { change: "changed", used_by }), "a.py", "pr:7"), "Pull request #7 touches f in a.py. Look at the change and say what can go wrong, also for what uses it, such as run in b.py, \\u0040c.py, x in d.py.");
assert.equal(partQuestion(part("f", { change: "new" }), "a.py", "branch"), "This branch adds f in a.py. Look at the change and say what can go wrong.");
assert.match(partQuestion(part("f", { change: "new" }), "a.py", "changes"), /^My uncommitted change adds/);

// A class with methods is a district, one without is a block.
assert.deepEqual(blocksOf([part("A", { kind: "class" }), part("A.f", { users: 2, tests: 1 }), part("B", { kind: "class" }), part("")]).map(({ path, commits }) => [path, commits]), [["A/the class itself", 0], ["A/f", 3], ["B", 0], ["outside functions", 0]]);

// The view.
const { page } = fakePage();
const asked = [];
const opened = [];
const errors = [];
let question = "";
const map = createMap({ get: (path) => new Promise((resolve, reject) => asked.push({ path, resolve, reject })), ask: (text) => { question = text; }, open: (...given) => opened.push(given), report: (error) => errors.push(error.message) });
const [fills, strokes, names, lines] = [new Set(), new Set(), [], []];
const at = {};
const pen = new Proxy({}, {
  get: (_t, name) => ({ measureText: () => ({ width: 1 }), fillText: (text) => names.push(text), fill: () => fills.add(at.fillStyle), quadraticCurveTo: () => lines.push(at.lineWidth), stroke: () => strokes.add(at.strokeStyle) })[name] || (() => {}),
  set: (_t, name, value) => { at[name] = value; return true; },
});
map.start();
Object.assign(page["map-canvas"], { clientWidth: 900, clientHeight: 600, getContext: () => pen });
globalThis.devicePixelRatio = 1;
globalThis.getComputedStyle = () => ({ fontFamily: "x" });
const drawn = (act) => {
  fills.clear();
  strokes.clear();
  lines.length = names.length = 0;
  act();
  return { colors: ["#eb6834", "#f3c969", "#e8ebf1", "#4a505c"].map((color) => fills.has(color)), lines: lines.length, strong: lines[0] > 1 };
};
const text = (id) => page[id].textContent.replaceAll("\u200e", "");
const rows = () => [...page["map-files"].children];
const row = (start) => rows().find((item) => item.textContent.replaceAll("\u200e", "").startsWith(start));
const click = (id) => page[id]["on click"]();
const headings = () => rows().filter((item) => item.className === "heading").map((item) => item.textContent);
const answer = async (value) => { asked.at(-1).resolve(value); await settle(); };
// A click on the block with this name, for a function that no part of the list names.
const choose = (name) => {
  for (let x = 0; x < 900; x += 15) {
    for (let y = 0; y < 600; y += 15) {
      page["map-canvas"]["on pointermove"]({ offsetX: x, offsetY: y });
      if (page["map-tip"].hidden || page["map-tip"].children[0].textContent !== name) continue;
      for (const type of ["pointerdown", "pointerup"]) page["map-canvas"][`on ${type}`]({ button: 0, clientX: x, clientY: y, offsetX: x, offsetY: y, pointerId: 1 });
      page["map-canvas"]["on pointerleave"]();
      fills.clear();
      strokes.clear();
      map.show("/work/demo"); // draws again
      return;
    }
  }
  assert.fail(`${name} is not in the city`);
};
// The same file with other code in it.
const more = async (some, rest = {}) => {
  click("map-reload");
  asked.at(-1).resolve({ ...data });
  await settle();
  lines.length = 0;
  await answer(file(some, rest));
};
const city = { name: "demo", folder: "src", since: "x", cut: false, files: ["a.py", "b.py", "c.js"].map((path) => [path, 500, 5, 1, false]) };

map.show("/work/demo");
await answer(city);
row("c.js").firstChild["on click"]();
assert.equal(page["map-inside"].hidden, true, "only Python can be opened");
row("a.py").firstChild["on click"]();
assert.equal(page["map-inside"].hidden, false);
click("map-inside");
assert.equal(asked.at(-1).path, "inside?path=src%2Fa.py&source=");
assert.match(text("map-sum"), /^Looking inside src\/a\.py…/);
const parts = [
  part("", { users: 1, tested: null }),
  part("load", { users: 2, tests: 1, complexity: 9, used_by: [["src/a.py", "Store.get", true], ["src/b.py", "run", false], ["src/b.py", "", true]] }),
  part("Store", { kind: "class", tested: false }),
  part("Store.get", { complexity: 4, tested: false }),
  part("lonely", { complexity: 7, tested: false }),
];
const links = [[3, 1, true], [1, 0, true], [4, 0, true]];
const before = drawn(() => {});
fills.clear();
await answer(file(parts, { links }));
assert.deepEqual([before.lines, lines.length], [0, 3], "all lines show");
assert.equal(page["map-back"].hidden, false);
assert.equal(text("map-sum"), "a.py: 1,200 lines, 3 functions.");
assert.deepEqual(headings(), ["No test found (2)", "Most used (2)"]);
assert.deepEqual(rows().slice(1, 3).map((item) => item.textContent.replaceAll("\u200e", "")), ["lonelycomplexity 7, 10 lines", "Store.getcomplexity 4, 10 lines"]);
assert.deepEqual([page["map-by-color"].hidden, page["map-by-part"].hidden, page["map-by-change"].hidden], [false, true, true]);
assert.match(text("map-since"), /places that use it/);
assert.match(page["map-canvas"].attributes["aria-label"], /every block is a function.*Escape/);
assert.ok(names.includes("Store") && names.includes("load") && names.includes("get"));

// Pointing at a row or choosing it leaves its own lines, and the list says who uses it.
assert.deepEqual([drawn(() => row("lonely").firstChild["on focus"]()).lines, drawn(() => row("lonely").firstChild["on blur"]()).lines], [1, 3]);
document.activeElement = row("load").firstChild;
assert.deepEqual(drawn(() => row("load").firstChild["on click"]()), { colors: [false, true, false, false], lines: 2, strong: true });
assert.equal(document.activeElement, rows()[0].firstChild, "the keyboard stays in the list");
assert.deepEqual(headings(), ["Used by (3)", "Uses in this file (1)"]);
assert.deepEqual(rows().slice(2, 5).map((item) => item.textContent.replaceAll("\u200e", "")), ["Store.get", "runsrc/b.py, may use it", "The filesrc/b.py"]);
assert.equal(text("map-card-name"), "load");
assert.deepEqual([page["map-inside"].hidden, page["map-diff"].hidden, page["map-ask"].textContent], [true, true, "Ask about this code"]);
click("map-ask");
assert.match(question, /^Read load in src\/a\.py/);
document.activeElement = row("← All").firstChild;
row("← All").firstChild["on click"]();
assert.deepEqual([page["map-card"].hidden, headings().length], [true, 2]);
assert.equal(document.activeElement, row("lonely").firstChild, "past the heading, which takes no focus");

// Read again, the file keeps its look and what is chosen.
row("lonely").firstChild["on click"]();
page["map-canvas"]["on keydown"]({ key: "+", preventDefault() {} });
click("map-reload");
assert.equal(asked.at(-1).path, "inside?path=src%2Fa.py&source=");
asked.at(-2).resolve(city);
await answer(file(parts, { links }));
assert.equal(text("map-card-name"), "lonely");
assert.equal(text("map-list-name"), "lonely", "the city read again does not take the list");
// A user in another file opens that file and is chosen there; a constant is outside functions.
row("← All").firstChild["on click"]();
row("load").firstChild["on click"]();
row("run").firstChild["on click"]();
assert.equal(asked.at(-1).path, "inside?path=src%2Fb.py&source=");
await answer(file([part("run"), part("")], { path: "src/b.py" }));
assert.equal(text("map-card-name"), "run");
// Escape goes back to the city as it was.
const escape = () => map.leave();
assert.equal(escape(), true);
assert.equal(document.activeElement, page["map-canvas"]);
assert.deepEqual([page["map-back"].hidden, text("map-list-name"), text("map-card-name")], [true, "Look at first", "a.py"]);
assert.match(text("map-since"), /commits since x/);
assert.match(page["map-canvas"].attributes["aria-label"], /every block is a file/);
assert.equal(escape(), false, "Escape in the city is not the map's");

// An error leaves the city, and says what went wrong.
click("map-inside");
asked.at(-1).reject(new Error("too long"));
await settle();
assert.deepEqual([errors.pop(), page["map-back"].hidden], ["too long", true]);
assert.equal(text("map-sum"), "3 files, 1,500 lines.");
// Going back before the answer: it is too late. The button hides, so the focus goes to the city.
for (const back of [() => click("map-back"), escape]) {
  document.activeElement = null;
  click("map-inside");
  assert.equal(document.activeElement, page["map-canvas"]);
  back();
  assert.equal(text("map-sum"), "3 files, 1,500 lines.");
  await answer(file(parts));
  assert.equal(page["map-back"].hidden, true);
}

// With changes lit: what changed, what uses it, and what is gone. The diff is one click away.
const change = (path, status = "changed") => ({ path, old_path: "", added: 1, removed: 1, status, note: "", hunks: [] });
const data = { title: "#7", cut: false, files: [change("src/a.py"), change("src/gone.py", "deleted"), change("src/c.js")] };
click("map-inside");
map.give("/work/demo", "pr:7", data);
assert.equal(asked.at(-1).path, "impact?source=pr%3A7");
asked.at(-2).resolve(file(parts));
await settle();
assert.equal(page["map-back"].hidden, true, "changes from the Review view show in the city");
rows()[0].children[1]["on click"]();
asked.at(-2).resolve({ touched: 0, uses: [], far: [], untested: [], unplaced: [], cut: false });
await settle();
assert.match(text("map-sum"), /^Looking inside/, "an answer about the city leaves the note");
click("map-reload");
asked.at(-1).resolve({ ...data });
await settle();
assert.deepEqual(asked.slice(-2).map((item) => item.path), ["impact?source=pr%3A7", "inside?path=src%2Fa.py&source=pr%3A7"], "a file that is still opening takes the new changes");
const lit = parts.map((item) => (item.name === "load" ? { ...item, change: "changed" } : item));
fills.clear();
lines.length = 0;
await answer(file(lit, { links, removed: ["old\u202e"] }));
assert.deepEqual([["#eb6834", "#f3c969", "#4a505c"].map((color) => fills.has(color)), lines.length], [[true, true, true], 1]);
assert.deepEqual(headings(), ["New and changed (1)", "Removed (1)", "Uses what changed (1)", "No test found (2)", "Most used (2)"]);
assert.ok(row("old\\u202e"));
assert.deepEqual([page["map-by-color"].hidden, page["map-by-part"].hidden, page["map-by-change"].hidden], [true, false, true]);
row("load").firstChild["on click"]();
assert.deepEqual([page["map-diff"].hidden, page["map-ask"].textContent], [false, "Ask what can go wrong"]);
click("map-diff");
assert.deepEqual(opened, [["pr:7", data, 0]]);
row("← All").firstChild["on click"]();
row("lonely").firstChild["on click"]();
assert.equal(page["map-diff"].hidden, true);
assert.deepEqual(drawn(() => row("← All").firstChild["on focus"]()).colors, [false, false, false, false]);
asked.at(-2).resolve({ touched: 0, uses: [], far: [], untested: [], unplaced: [], cut: false });
await settle();
assert.equal(text("map-list-name"), "lonely", "a late answer about the city does not take the list");
click("map-back");
assert.deepEqual([page["map-diff"].hidden, page["map-by-part"].hidden, page["map-by-change"].hidden, text("map-list-name")], [true, true, false, "Changed files"]);
// Only changed Python files that are still there have the button.
assert.deepEqual(rows().map((item) => item.children.length).slice(0, 3), [2, 1, 1]);
rows()[0].children[1]["on click"]();
assert.equal(asked.at(-1).path, "inside?path=src%2Fa.py&source=pr%3A7");
await answer(file(lit, { links }));

// When a file cannot be opened from the list, the keyboard stays on its button.
click("map-back");
document.activeElement = rows()[0].children[1];
rows()[0].children[1]["on click"]();
asked.at(-1).reject(new Error("too long"));
await settle();
assert.deepEqual([errors.pop(), document.activeElement === rows()[0].children[1]], ["too long", true]);
rows()[0].children[1]["on click"]();
await answer(file(lit, { links }));

// The pointer finds a function, says what it is, and a click chooses it.
Object.assign(document.getElementById("map-tip"), { offsetWidth: 10, offsetHeight: 10 });
const tips = new Set();
let spot = null;
for (let x = 0; x < 900; x += 15) {
  for (let y = 0; y < 600; y += 15) {
    page["map-canvas"]["on pointermove"]({ offsetX: x, offsetY: y });
    if (page["map-tip"].hidden) continue;
    tips.add(page["map-tip"].children[0].textContent);
    if (page["map-tip"].children[0].textContent === "load") spot = [x, y];
  }
}
assert.deepEqual([...tips].sort(), ["Outside functions", "Store (class)", "Store.get", "load", "lonely"]);
const press = (type) => page["map-canvas"][`on ${type}`]({ button: 0, clientX: spot[0], clientY: spot[1], offsetX: spot[0], offsetY: spot[1], pointerId: 1 });
page["map-canvas"].setPointerCapture = () => {};
press("pointerdown");
press("pointerup");
assert.equal(text("map-card-name"), "load");

// Faint and strong colors, what is chosen, and no more lines and rows than can be read.
row("← All").firstChild["on click"]();
await more([part("a", { change: "changed", users: 1 }), part("b", { change: "new", users: 3 }), part("c")], { links: [[0, 1, true]] });
assert.deepEqual(headings(), ["New and changed (2)", "Most used (2)"], "what changed itself is not named again");
assert.ok(rows()[1] === row("b"), "the most used first");
assert.deepEqual(drawn(() => choose("c")).colors, [true, true, true, false]);
assert.ok(strokes.has("#ffffff"), "what is chosen has a white edge");
await more([part("a"), part("b")]);
assert.deepEqual([drawn(() => {}).colors[1], drawn(() => choose("a")).colors[1], strokes.has("#ffffff")], [false, true, false]);
assert.equal(rows().at(-1).textContent, "Some calls through objects are missed.");
row("← All").firstChild["on click"]();
await more([part("a", { tested: null }), part("b", { users: 1 }), part("c", { users: 2 })], { cut: true });
assert.deepEqual(headings(), ["Most used (2)"]);
assert.ok(rows()[1] === row("c"));
await more(Array.from({ length: 200 }, (_, at) => part(`f${at}`, { users: 1 })), { links: Array.from({ length: 199 }, (_, at) => [at + 1, 0, true]) });
assert.deepEqual([rows().filter((item) => item.children.length).length, lines.length], [40, 120]);

// Read again it keeps how it is turned. A constant that uses something is outside functions.
click("map-above");
await more([part("load", { used_by: [["src/b.py", "LIMIT", true]], users: 1 })]);
assert.equal(page["map-above"].attributes["aria-pressed"], "true");
row("load").firstChild["on click"]();
row("LIMIT").firstChild["on click"]();
await answer(file([part("run", { change: "new" }), part("")], { path: "src/b.py" }));
assert.equal(text("map-card-name"), "Outside functions");
assert.equal(page["map-above"].attributes["aria-pressed"], "false", "another file starts from the front");
row("← All").firstChild["on click"]();
row("run").firstChild["on click"]();
assert.equal(page["map-diff"].hidden, true, "no diff is known for this file");
click("map-back");
// Two files opened one after the other: the first one's error is too late.
rows()[0].children[1]["on click"]();
rows()[0].children[1]["on click"]();
asked.at(-2).reject(new Error("late"));
await answer(file(lit, { links }));
assert.deepEqual([errors.length, page["map-back"].hidden], [0, false]);
row("load").firstChild["on click"]();
assert.equal(page["map-diff"].hidden, false);
page["map-canvas"]["on pointermove"]({ offsetX: spot[0], offsetY: spot[1] });
assert.equal(page["map-tip"].hidden, false);
click("map-back");
assert.deepEqual([page["map-diff"].hidden, page["map-tip"].hidden], [true, true]);

// Another project closes the file.
rows()[0].children[1]["on click"]();
await answer(file(lit, { links }));
assert.equal(page["map-back"].hidden, false);
const before_other = asked.length;
map.show("/work/other");
assert.equal(page["map-back"].hidden, true);
assert.deepEqual(asked.slice(before_other).map((item) => item.path), ["map"], "the other project is not asked for this file");
assert.equal(errors.length, 0);
console.log("inside checks passed");
