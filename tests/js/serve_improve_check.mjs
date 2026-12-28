// Checks what to improve in the Map view: the words, the tasks, what lights up and the ways in and back.
import assert from "node:assert/strict";
import { findingFacts, findingLabel, improveNotes, improveSummary, improveTask } from "../../src/cli/serve/static/js/improve.js";
import { createMap } from "../../src/cli/serve/static/js/map.js";
import { fakePage, settle } from "./fake_page.mjs";

const hard = { path: "src/app/a.py", name: "run", kind: "function", line: 1200, lines: 1348, complexity: 104, commits: 28, more: 2 };
const large = { path: "src/app/a.py", name: "", kind: "file", line: 1, lines: 6559, complexity: 64, commits: 1, more: 0 };
const use = { user: "base", used: "app", count: 2, against: true, new: false, folder: "src", places: [["src/base/b.py", "save", "src/app/a.py", "run"], ["src/base/b.py", "", "src/app/a.py", "run"]] };
const data = (more = {}) => ({ functions: [hard], files: [large, { ...large, path: "web/x.js" }], uses: [use], unplaced: [], cut: false, ...more });

// Words.
assert.deepEqual([hard, large, use, { ...hard, name: "a\u202e" }].map(findingLabel), ["run", "src/app/a.py", "base → app", "a\\u202e"]);
const rest = { ...hard, name: "", kind: "rest" };
assert.equal(findingLabel(rest), "Outside functions");
assert.match(improveTask(rest), /^The code outside functions in src\/app\/a\.py \(line/);
assert.deepEqual(findingFacts(hard), ["Complexity 104, 1,348 lines", "Its file changed in 28 commits", "2 more like it in this file"]);
assert.deepEqual(findingFacts(large), ["6,559 lines", "Changed in 1 commit"]);
assert.match(findingFacts(use).join(), /^2 uses,Against the way/);
assert.equal(improveSummary(data()), "1 complicated function, 2 large files, 1 use against the others.");
for (const more of [{ cut: true }, { unplaced: ["a\u202e.py"] }]) {
  assert.match(improveSummary(data(more)), /Not everything/);
  assert.equal(improveNotes(data(more)).length, 2);
}
assert.match(improveNotes(data({ unplaced: ["a\u202e.py"] }))[0], /a\\u202e\.py$/);
assert.equal(improveNotes(data()).length, 1);

// Every task asks for a plan and attaches no file, whatever a stranger called it.
assert.match(improveTask(hard), /^run in src\/app\/a\.py \(line 1200\) has a complexity of 104 in 1,348 lines, and its file changed in 28 commits lately\. .*tests/);
assert.match(improveTask(large), /^src\/app\/a\.py has 6,559 lines and changed in 1 commit lately\./);
assert.match(improveTask(use), /^src\/base uses src\/app, against the way of the other uses, in 2 places, for example save in src\/base\/b\.py uses run of src\/app\/a\.py\./);
const strange = "@x\u202e\ny"; // a path; the names in the code are Python's own
for (const found of [{ ...hard, path: strange }, { ...large, path: strange }, { ...use, user: strange, folder: "", places: [[strange, "a", strange, "b"]] }]) {
  const task = improveTask(found);
  assert.match(task, /Do not edit anything yet\.$/);
  assert.doesNotMatch(task, /[\u202e\n@]/);
}

// The view.
const { page } = fakePage();
const asked = [];
const errors = [];
let question = "";
const map = createMap({ get: (path) => new Promise((resolve, reject) => asked.push({ path, resolve, reject })), ask: (text) => { question = text; }, open() {}, report: (error) => errors.push(error.message) });
const fills = new Set(); // the colors of the blocks, not those of the names
let color = "";
const pen = new Proxy({}, { get: (_t, name) => (name === "measureText" ? () => ({ width: 1 }) : name === "fill" ? () => fills.add(color) : () => {}), set: (_t, name, value) => { if (name === "fillStyle") color = value; return true; } });
map.start();
Object.assign(page["map-canvas"], { clientWidth: 900, clientHeight: 600, getContext: () => pen });
globalThis.devicePixelRatio = 1;
globalThis.getComputedStyle = () => ({ fontFamily: "x" });
const text = (id) => page[id].textContent.replaceAll("\u200e", "");
const items = () => [...page["map-files"].children];
const row = (start) => items().find((item) => item.textContent.replaceAll("\u200e", "").startsWith(start));
const press = (start) => row(start).firstChild["on click"]();
const click = (id) => page[id]["on click"]();
const headings = () => items().filter((item) => item.className === "heading").map((item) => item.textContent);
const waiting = (start) => asked.findLast((item) => item.path.startsWith(start));
const answer = async (start, value) => { waiting(start).resolve(value); await settle(); };
// The project is a folder of its checkout, so paths start with it.
const city = { name: "demo", folder: "src", since: "x", cut: false, files: [["app/a.py", 6559, 28, 104, false], ["base/b.py", 500, 5, 1, false], ["base/c.py", 500, 5, 1, false]] };
const part = { name: "run", kind: "function", line: 1, lines: 2, complexity: 1, users: 0, tests: 0, tested: true, change: "", used_by: [] };
const file = { path: "src/app/a.py", lines: 3, parts: [part], links: [], removed: [], cut: false, fits: true, unplaced: [] };
const unit = (name, layer) => ({ name, layer, files: 3, changed: 0, inner: false });
const folders = { path: "src", units: [unit("app", 0), unit("base", 1)], arrows: [use], new_against: [], unplaced: [], compared: false, cut: false };
const legends = ["map-by-color", "map-by-change", "map-by-part", "map-by-folder", "map-by-work"];
const shownLegend = () => legends.filter((id) => !page[id].hidden).join();
const WAYS = { city: "map-by-color", improve: "map-by-work", folders: "map-by-folder", file: "map-by-color" };
const isWhole = (what, back) => {
  assert.equal(shownLegend(), WAYS[what]);
  assert.deepEqual([page["map-back"].hidden, page["map-folders"].hidden, page["map-improve"].hidden], what === "city" ? [true, false, false] : [false, true, true]);
  if (back) assert.equal(text("map-back"), back);
  assert.match(page["map-canvas"].attributes["aria-label"], { city: /block is a file/, improve: /something to improve/, folders: /block is a folder/, file: /block is a function/ }[what]);
  assert.match(text("map-sum"), { city: /files, /, improve: /complicated/, folders: /between them/, file: /function/ }[what]);
};

legends.forEach((id) => { document.getElementById(id).hidden = id !== "map-by-color"; });
document.getElementById("map-back").hidden = document.getElementById("map-card").hidden = true; // as in the page
map.show("/work/demo");
await answer("map", city);
isWhole("city");
click("map-improve");
assert.equal(document.activeElement, page["map-canvas"], "the button hides, so the focus moves");
assert.equal(asked.at(-1).path, "improve");
fills.clear();
await answer("improve", data());
isWhole("improve", "← City");
assert.deepEqual(headings(), ["Complicated functions (1)", "Large files (2)", "Against the others (1)"]);
assert.ok(fills.has("#eb6834") && fills.has("#4a505c"), "files with a finding light up, the others do not");
assert.equal(page["map-card"].hidden, true);

// A function: its place, the task and its code. Back leads here, and it is still chosen.
press("run");
assert.deepEqual([text("map-card-name"), text("map-inside"), page["map-inside"].hidden, text("map-ask")], ["run", "Look inside", false, "Hand to Sophon"]);
assert.match(text("map-card-facts"), /^src\/app\/a\.py, line 1,200Complexity 104/);
assert.equal(row("run").firstChild.attributes["aria-pressed"], "true");
assert.ok(fills.has("#f3c969"));
click("map-ask");
assert.equal(question, improveTask(hard));
click("map-inside");
assert.equal(asked.at(-1).path, "inside?path=src%2Fapp%2Fa.py&source=");
await answer("inside", file);
isWhole("file", "← Improve");
assert.equal(text("map-card-name"), "run");
click("map-ask");
assert.match(question, /^Read run in/);
assert.equal(map.leave(), true);
isWhole("improve", "← City");
assert.equal(text("map-card-name"), "run");

// A file that is not Python has no inside. A use opens its folders, with the use chosen; back leads here.
press("web/x.js");
assert.equal(page["map-inside"].hidden, true);
press("base → app");
page["map-files"].scrollTop = 70;
assert.equal(text("map-inside"), "Show the folders");
click("map-ask");
assert.equal(question, improveTask(use));
click("map-inside");
assert.equal(asked.at(-1).path, "folders?source=&path=src");
await answer("folders", folders);
isWhole("folders", "← Improve");
assert.equal(text("map-card-name"), "base → app");
page["map-files"].scrollTop = 0;
press("save uses run");
await answer("inside", file);
isWhole("file", "← Folders");
click("map-back");
isWhole("folders", "← Improve");
click("map-back");
isWhole("improve", "← City");
assert.deepEqual([text("map-card-name"), page["map-files"].scrollTop], ["base → app", 70]);

// Refresh reads it again and keeps the choice made meanwhile, the place in the list and the focus.
click("map-reload");
press("run");
row("web/x.js").firstChild.focus();
const focused = document.activeElement;
page["map-files"].scrollTop = 30;
await answer("map", city);
await answer("improve", data({ functions: [{ ...hard }] }));
assert.deepEqual([page["map-card"].hidden, text("map-card-name"), page["map-files"].scrollTop], [false, "run", 30]);
assert.notEqual(document.activeElement, focused, "the list is a new one");
assert.equal(document.activeElement, row("web/x.js").firstChild);

// Another one with the same name, in another file or folder, is not the chosen one.
const twin = { ...hard, path: "src/base/b.py", commits: 99 };
const other = { ...use, folder: "src/app", count: 9 };
for (const [name, facts, more] of [["run", /28 commits/, { functions: [twin, hard] }], ["base → app", /^2 uses/, { uses: [other, use] }]]) {
  press(name);
  click("map-reload");
  await answer("map", city);
  await answer("improve", data(more));
  assert.equal(page["map-card"].hidden, false);
  assert.match(text("map-card-facts"), facts);
}
await (async () => { click("map-reload"); await answer("map", city); waiting("improve").reject(new Error("busy")); await settle(); })();
assert.equal(errors.pop(), "busy");
isWhole("improve", "← City");
click("map-reload");
await answer("map", city);
await answer("improve", data({ uses: [] }));
assert.equal(page["map-card"].hidden, true, "what is gone is no longer chosen");
click("map-reload");
await answer("map", city);
fills.clear();
await answer("improve", data({ functions: [], files: [], uses: [] }));
assert.ok(!fills.has("#eb6834"), "what is gone no longer lights up");
assert.equal(map.leave(), true);
isWhole("city");
assert.equal(map.leave(), false);

// Each list starts at its top, and a use asked for after a file wins over it.
click("map-improve");
await answer("improve", data({ functions: [rest, hard] }));
press("Outside functions");
click("map-inside");
press("base → app");
click("map-inside");
await answer("folders", folders);
await answer("inside", file);
isWhole("folders", "← Improve");
map.leave();
page["map-files"].scrollTop = 90;
map.leave();
assert.equal(page["map-files"].scrollTop, 0);

// An error, going back before the answer, and nothing found.
click("map-improve");
waiting("improve").reject(new Error("busy"));
await settle();
assert.equal(errors.pop(), "busy");
isWhole("city");
click("map-improve");
const late = waiting("improve");
map.leave();
isWhole("city");
late.resolve(data());
await settle();
isWhole("city");
click("map-improve");
const failed = waiting("improve");
map.leave();
failed.reject(new Error("too late"));
await settle();
assert.deepEqual(errors, []);
click("map-improve");
await answer("improve", data({ functions: [], files: [], uses: [] }));
assert.match(items()[0].textContent, /Nothing stands out/);
map.leave();

// The last click counts.
click("map-improve");
click("map-folders");
await answer("folders", folders);
await answer("improve", data());
isWhole("folders", "← City");
map.leave();
isWhole("city");
click("map-folders");
click("map-improve");
await answer("improve", data());
await answer("folders", folders);
isWhole("improve");
map.leave();
press("app/a.py");
click("map-inside");
click("map-improve");
await answer("improve", data());
await answer("inside", file);
isWhole("improve");

// The code cannot be read again: what was found goes too.
click("map-reload");
waiting("map").reject(new Error("no git here"));
await settle();
await answer("improve", data());
map.show("/work/demo");
await answer("map", city);
isWhole("city");
click("map-improve");
await answer("improve", data());

// Changes from the Review view show in the city, and another project has nothing of this one.
map.give("/work/demo", "", null);
isWhole("city");
click("map-improve");
await answer("improve", data());
const before = asked.length;
map.show("/work/other");
assert.deepEqual(asked.slice(before).map((item) => item.path), ["map"]);
await answer("map", city);
isWhole("city");

// Any order of clicks and answers ends in one whole view.
let seed = 11;
const random = (most) => { seed = (seed * 48271) % 2147483647; return seed % most; };
const open = [];
const push = asked.push.bind(asked);
asked.push = (item) => { open.push(item); return push(item); };
const reply = () => {
  const [item] = open.splice(random(open.length), 1);
  if (item.path === "map") item.resolve(city);
  else if (!random(6)) item.reject(new Error("busy"));
  else item.resolve(item.path === "improve" ? data() : item.path.startsWith("inside") ? file : folders);
};
const actions = [
  () => page["map-folders"].hidden || click("map-folders"),
  () => page["map-improve"].hidden || click("map-improve"),
  () => page["map-card"].hidden || page["map-inside"].hidden || click("map-inside"),
  () => click("map-reload"),
  () => map.leave(),
  () => { const buttons = items().map((item) => item.firstChild).filter((node) => node?.["on click"]); if (buttons.length) buttons[random(buttons.length)]["on click"](); },
];
const seen = new Set();
for (let round = 0; round < 1000; round += 1) {
  for (let step = 0; step < 12; step += 1) {
    if (open.length && random(2)) reply();
    else actions[random(actions.length)]();
    await settle();
  }
  while (open.length) { reply(); await settle(); }
  const label = page["map-canvas"].attributes["aria-label"];
  const what = /to improve/.test(label) ? "improve" : /is a folder/.test(label) ? "folders" : /is a function/.test(label) ? "file" : "city";
  isWhole(what);
  if (!page["map-card"].hidden) assert.equal(text("map-ask") === "Hand to Sophon", what === "improve", `round ${round}`);
  seen.add(`${what} ${text("map-back")}`);
}
assert.ok(["improve ← City", "folders ← City", "folders ← Improve", "file ← City", "file ← Folders", "file ← Improve"].every((one) => seen.has(one)), [...seen].join());

console.log("improve checks passed");
