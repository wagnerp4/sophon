// Checks a change block by block in the Map view: the words, the tasks, the order, the notes and the ways in and back.
import assert from "node:assert/strict";
import { shade } from "../../src/cli/serve/static/js/city.js";
import { createMap } from "../../src/cli/serve/static/js/map.js";
import { CUTTING, notesTask, stepFacts, stepLabel, stepQuestion, stepsNotes, useText } from "../../src/cli/serve/static/js/steps.js";
import { fakePage, settle } from "./fake_page.mjs";

const { page } = fakePage();
const hunk = (text) => ({ header: "", lines: [["-", 4, null, "old"], ["+", null, 4, text]] });
const block = (path, name, more = {}) => ({ path, name, kind: "function", change: "changed", line: 4, added: 1, removed: 1, complexity: 7, users: 0, tests: 0, tested: true, note: "", used_by: [], hunks: [hunk(name || path)], ...more });
const run = block("src/app/a.py", "run", { users: 6, tests: 1, used_by: [["src/base/b.py", "save", "run", true, false], ["src/base/b.py", "", "run", false, false], ...["c", "d", "e"].map((who) => ["src/app/a.py", who, "run", true, false])] });
const gone = block("src/app/a.py", "old", { change: "removed", complexity: 1, users: 1, tested: null, used_by: [["src/base/c.py", "x", "old", true, true]] });
const doc = block("README.md", "", { kind: "file", change: "new", complexity: 0, tested: null, note: "Binary file.", line: 0, hunks: [] });
const answerOf = (steps, more = {}) => ({ source: "branch", title: "This branch", steps, unplaced: [], cut: false, ...more });

// Words.
assert.deepEqual([run, { ...run, name: "C", kind: "class" }, { ...run, name: "", kind: "rest" }, doc, { ...run, name: "a\u202e" }].map(stepLabel), ["run", "C (class)", "Outside functions", "The whole file", "a\\u202e"]);
assert.deepEqual(stepFacts(run), ["Changed", "Complexity 7", "Used by 6 places and 1 test"]);
assert.deepEqual(stepFacts(gone), ["Removed", "Something removed is still used", "Used by 1 place"]);
assert.deepEqual(stepFacts({ ...doc, tested: false }), ["New", "No test found that leads to it", "Binary file."]);
assert.equal(useText(gone.used_by[0]), "x in src/base/c.py uses old, which is removed");
assert.equal(useText(run.used_by[1]), "The file in src/base/b.py may use run");
assert.equal(stepsNotes(answerOf([])).length, 1);
assert.match(stepsNotes(answerOf([], { unplaced: ["a\u202e.py"], cut: true })).join(), /a\\u202e\.py,There is more/);
assert.equal(stepQuestion(run, "pr:12"), "Look at what pull request #12 changes: run in src/app/a.py, line 4. Say what can go wrong, also for what uses it, such as save in src/base/b.py, src/base/b.py, c in src/app/a.py. Do not edit anything yet.");
assert.match(stepQuestion(gone, "changes"), /^Look at what my uncommitted changes removes?: old in/);
assert.match(stepQuestion({ ...run, name: "", kind: "rest" }, "branch"), /this branch changes: the code outside functions in src/);
assert.equal(notesTask([[run, "why?"], [doc, "typo"]], "branch"), "I looked at this branch block by block. My notes:\n- run in src/app/a.py, line 4: why?\n- README.md: typo\nGo through them one by one: say if the note is right, and fix it if it is.");
assert.match(notesTask([[run, "x"]], "pr:3"), /Do not edit anything\.$/);
// A stranger's names attach no file and hide nothing.
const strange = { ...run, path: "@x\u202e\ny.py", name: "@n", used_by: [["@u\n.py", "@w", "z", true, false]] };
for (const text of [stepQuestion(strange, "pr:1"), notesTask([[strange, "n"]], "pr:1").split("\n")[1]]) assert.doesNotMatch(text, /[\u202e\n@]/);

// The view.
const asked = [];
const errors = [];
const opened = [];
let question = "";
const map = createMap({ get: (path) => new Promise((resolve, reject) => asked.push({ path, resolve, reject })), ask: (text) => { question = text; }, open: (...what) => opened.push(what), report: (error) => errors.push(error.message) });
let fills = new Set();
let color = "";
const pen = new Proxy({}, { get: (_t, name) => (name === "measureText" ? () => ({ width: 1 }) : name === "fill" ? () => fills.add(color) : () => {}), set: (_t, name, value) => { if (name === "fillStyle") color = value; return true; } });
map.start();
Object.assign(page["map-canvas"], { clientWidth: 900, clientHeight: 600, getContext: () => pen });
globalThis.devicePixelRatio = 1;
globalThis.getComputedStyle = () => ({ fontFamily: "x" });
const text = (id) => page[id].textContent.replaceAll("\u200e", "");
const items = () => [...page["map-files"].children];
const rowOf = (name) => items().find((item) => item.step && item.textContent.replaceAll("\u200e", "").startsWith(name));
const click = (id) => page[id]["on click"]();
const waiting = (start) => asked.findLast((item) => item.path.startsWith(start));
const answer = async (start, value) => { waiting(start).resolve(value); await settle(); };
const type = (value) => { page["step-note"].value = value; page["step-note"]["on input"](); };
const key = (name, more = {}) => { const event = { key: name, stopped: false, preventDefault() {}, stopPropagation() { this.stopped = true; }, ...more }; page["step-note"]["on keydown"](event); return event; };
const city = { name: "demo", folder: "src", since: "x", cut: false, files: [["app/a.py", 6559, 28, 104, false], ["base/b.py", 500, 5, 1, false], ["base/c.py", 500, 5, 1, false], ["far/z.py", 500, 5, 1, false]] };
const file = (path) => ({ path, old_path: "", status: "changed", note: "", added: 1, removed: 1, hunks: [hunk("x")] });
const change = { source: "branch", title: "This branch", note: "", cut: false, files: [file("src/app/a.py"), file("README.md"), file("src/base/c.py")] };
const impact = { touched: 0, uses: [], far: [], untested: [], unplaced: [], cut: false };
const part = { name: "save", kind: "function", line: 1, lines: 2, complexity: 1, users: 0, tests: 0, tested: true, change: "", used_by: [] };
const inside = { path: "src/base/b.py", lines: 3, parts: [part], links: [], removed: [], cut: false, fits: true, unplaced: [] };
const c = block("src/base/c.py", "x");
const all = () => [gone, run, c, doc];
const at = () => text("step-name");
const isCity = () => { assert.deepEqual([page["map-step"].hidden, page["map-back"].hidden, page["map-by-step"].hidden, page["map-steps"].hidden], [true, true, true, false]); };
const isSteps = () => {
  assert.deepEqual([page["map-step"].hidden, page["map-back"].hidden, page["map-by-step"].hidden, page["map-by-change"].hidden, page["map-card"].hidden], [false, false, false, true, true]);
  assert.deepEqual(["map-steps", "map-folders", "map-improve"].map((id) => page[id].hidden), [true, true, true]);
  assert.equal(text("map-back"), "← City");
};
for (const id of ["map-back", "map-card", "map-step", "map-steps", "map-by-change", "map-by-step"]) document.getElementById(id).hidden = true; // as in the page
map.show("/work/demo");
await answer("map", city);
assert.equal(page["map-steps"].hidden, true, "there is nothing to go through without a change");

// From the Review view, straight to the first block.
map.give("/work/demo", "branch", change, true);
map.show("/work/demo");
assert.equal(waiting("steps").path, "steps?source=branch");
page["map-canvas"].focus();
fills.clear();
await answer("steps", answerOf(all()));
isSteps();
assert.equal(document.activeElement, page["step-next"], "Enter goes on");
assert.deepEqual([at(), text("map-sum")], ["1. old", "0 of 4 blocks seen."]);
assert.equal(text("step-facts"), "src/app/a.py:4. Removed. Something removed is still used. Used by 1 place");
assert.equal(text("step-uses"), "x in src/base/c.py uses old, which is removed");
assert.match(text("step-diff"), /old/);
assert.equal(page["step-inside"].hidden, true, "removed code has no inside");
assert.deepEqual([page["step-back"].disabled, page["step-hand"].hidden], [true, true]);
assert.deepEqual(items().filter((item) => item.className === "heading").map((item) => item.textContent), ["src/app/a.py (2)", "src/base/c.py (1)", "README.md (1)"]);
assert.ok(fills.has("#eb6834") && fills.has("#f3c969") && fills.has("#4a505c") && !fills.has("#4f7fd6"));
await answer("impact", impact); // it comes later and changes nothing here
isSteps();
assert.equal(at(), "1. old");

// A click in the city goes to the first block of a file that was not seen, or to who uses the block.
const canvas = page["map-canvas"];
const clickOn = (name) => {
  Object.assign(canvas, { setPointerCapture() {} });
  document.getElementById("map-tip").offsetWidth = page["map-tip"].offsetHeight = 0;
  for (let y = 0; y < 600; y += 4) {
    for (let x = 0; x < 900; x += 4) {
      canvas["on pointermove"]({ offsetX: x, offsetY: y });
      if (page["map-tip"].hidden || !text("map-tip").startsWith(name)) continue;
      const tip = text("map-tip");
      for (const type of ["pointerdown", "pointerup"]) canvas[`on ${type}`]({ button: 0, clientX: x, clientY: y, offsetX: x, offsetY: y, pointerId: 1 });
      canvas["on pointerleave"]();
      return tip;
    }
  }
  throw new Error(`${name} is not in the city`);
};
assert.equal(clickOn("base/c.py"), "base/c.py1 block, 0 seenx in src/base/c.py uses old, which is removed");
assert.equal(at(), "3. x");
clickOn("app/a.py");
assert.equal(at(), "1. old");

// Next ticks it off. The users beyond the first five are counted.
click("step-next");
assert.deepEqual([at(), text("map-sum")], ["2. run", "1 of 4 blocks seen."]);
assert.match(text("step-diff"), /old.*run/, "the lines are those of this block");
assert.match(rowOf("old").textContent, /✓/);
assert.doesNotMatch(rowOf("run").textContent, /✓/);
assert.equal(rowOf("run").firstChild.attributes["aria-pressed"], "true");
assert.match(text("step-uses"), /and 2 more$/);
fills.clear();
clickOn("app/a.py"); // the first one was seen, so this one stays
assert.equal(at(), "2. run");
assert.ok(fills.has(shade("#f3c969", 0.62)), "the block of a user is yellow");
clickOn("base/b.py");
assert.equal(waiting("inside").path, "inside?path=src%2Fbase%2Fb.py&source=branch");
map.leave();
isSteps();
click("step-ask");
assert.equal(question, stepQuestion(run, "branch"));

// A note stays with its block; Enter goes on, but not while a character is being composed.
type("why?");
assert.deepEqual([page["step-hand"].hidden, text("step-hand")], [false, "Hand over 1 note"]);
key("Enter", { isComposing: true });
assert.equal(at(), "2. run");
key("Enter");
assert.deepEqual([at(), page["step-note"].value], ["3. x", ""]);
assert.match(rowOf("run").textContent, /✎✓/);
type("   ");
assert.equal(text("step-hand"), "Hand over 1 note", "empty is no note");
assert.equal(key("Escape").stopped, true, "Escape only leaves the field");
isSteps();
click("step-back");
assert.deepEqual([at(), page["step-note"].value], ["2. run", "why?"]);
assert.equal(text("map-sum"), "2 of 4 blocks seen.", "going back unticks nothing");
fills.clear();
rowOf("x").firstChild["on click"]();
assert.ok(fills.has("#4f7fd6"), "a file that is done turns blue");

// Into a file and back to the same block, with the list where it was.
click("step-back");
page["map-files"].scrollTop = 50;
click("step-inside");
assert.equal(waiting("inside").path, "inside?path=src%2Fapp%2Fa.py&source=branch");
page["step-uses"].children[0]["on click"](); // the last click counts
assert.equal(waiting("inside").path, "inside?path=src%2Fbase%2Fb.py&source=branch");
await answer("inside", inside);
assert.deepEqual([page["map-step"].hidden, text("map-back"), text("map-card-name")], [true, "← Steps", "save"]);
assert.equal(map.leave(), true);
isSteps();
assert.deepEqual([at(), page["map-files"].scrollTop], ["2. run", 50]);

// The end: what is left is the hand-over.
click("step-next");
click("step-next");
assert.deepEqual([at(), page["step-diff"].hidden, page["step-inside"].hidden], ["4. The whole file", true, true]);
click("step-next");
assert.deepEqual([at(), text("step-facts"), page["step-next"].hidden, page["step-note"].hidden], ["That was all", "You wrote 1 note.", true, true]);
assert.equal(document.activeElement, page["step-hand"]);
click("step-hand");
assert.equal(question, notesTask([[run, "why?"]], "branch"));

// Read again: what has other lines is no longer seen, its note stays, and the end is no longer the end.
const fixed = { ...run, hunks: [hunk("fixed")] };
map.give("/work/demo", "branch", change, false);
isCity();
click("map-steps");
await answer("steps", answerOf([gone, fixed, c, doc]));
assert.deepEqual([at(), page["step-note"].value, text("map-sum")], ["2. run", "why?", "3 of 4 blocks seen."]);
type("");
assert.equal(page["step-hand"].hidden, true);
click("step-next");
assert.equal(at(), "That was all");
assert.equal(document.activeElement, page["map-canvas"]);

// Refresh keeps the block that shows, also when another one comes before it, and what is typed meanwhile.
click("step-back");
assert.equal(at(), "4. The whole file");
const refresh = async (steps) => { click("map-reload"); await answer("map", city); await answer("review", change); await answer("steps", steps); };
click("map-reload");
type("typed");
await answer("map", city);
await answer("review", change);
await answer("steps", answerOf([block("src/far/z.py", "new"), ...all()]));
assert.deepEqual([at(), page["step-note"].value], ["5. The whole file", "typed"]);
await refresh(answerOf([gone, c]));
assert.equal(at(), "3. The whole file", "it has a note");
type("");
await refresh(answerOf([gone, c]));
assert.equal(at(), "That was all", "the block is gone and the others are seen");
await refresh(answerOf(all()));
assert.equal(at(), "That was all", "the old lines were seen as well");
rowOf("run").firstChild["on click"]();
click("map-reload");
await answer("map", city);
await answer("review", change);
waiting("steps").reject(new Error("busy"));
await settle();
assert.equal(errors.pop(), "busy");
isSteps();
assert.equal(at(), "2. run");

// The answer to an older question comes too late, also when it is an error.
for (const end of [(old) => old.resolve(answerOf([doc])), (old) => old.reject(new Error("old"))]) {
  click("map-reload");
  await answer("map", city);
  await answer("review", change);
  const old = waiting("steps");
  click("map-reload");
  await answer("map", city);
  await answer("review", change);
  end(old);
  await settle();
  assert.deepEqual([errors.length, text("map-sum")], [0, "4 of 4 blocks seen."]);
  await answer("steps", answerOf(all()));
}

// The blocks of a file that the change names in another way, and one that is shown as a whole.
map.give("/work/demo", "branch", { ...change, files: [{ ...file("src/app/new.py"), old_path: "src/app/a.py", status: "renamed" }] }, true);
await answer("steps", answerOf([block("src/app/new.py", "", { kind: "file", hunks: [hunk("whole")] })]));
assert.equal(clickOn("app/a.py"), "app/a.py1 block, 0 seen");
click("step-inside");
await answer("inside", { ...inside, path: "src/app/new.py", parts: [part, { ...part, name: "", kind: "rest" }] });
assert.equal(page["map-card"].hidden, true, "no function is chosen in it");
map.leave();
assert.match(text("step-diff"), /whole/);
map.give("/work/demo", "branch", change, true);
await answer("steps", answerOf(all()));
rowOf("run").firstChild["on click"]();

// When other changes cannot be read, the blocks of the old ones go too.
const plain = document.getElementById;
page["map-source"].parentElement = { appendChild: (made) => { page.menu = Object.assign(made, { remove: () => { page.menu = undefined; } }); } };
document.getElementById = (id) => (id === "menu" ? page.menu || null : plain(id));
click("map-source");
page.menu.children.filter((item) => item["on click"])[1]["on click"]();
document.getElementById = plain;
await answer("review", { ...change, source: "changes" });
assert.equal(waiting("steps").path, "steps?source=changes");
isCity(); // the old blocks do not stand under the new name
await answer("impact", impact);
assert.equal(text("map-sum"), CUTTING);
waiting("steps").reject(new Error("no"));
await settle();
assert.equal(errors.pop(), "no");
isCity();
map.give("/work/demo", "branch", change, true);
await answer("steps", answerOf(all()));
rowOf("run").firstChild["on click"]();

// Another change has its own notes. One that cannot be read leaves no old blocks behind.
type("mine");
map.give("/work/demo", "changes", { ...change, source: "changes" }, true);
await answer("steps", answerOf([c, { ...run, hunks: [hunk("other")] }], { source: "changes" }));
assert.deepEqual([at(), page["step-note"].value, text("map-sum")], ["2. run", "", "1 of 2 blocks seen."], "the same lines count as seen in both");
click("map-back");
isCity();
click("map-steps");
const late = waiting("steps");
click("map-improve");
late.resolve(answerOf(all()));
await settle();
assert.equal(page["map-step"].hidden, true, "the last click counts");
map.leave();
isCity();
for (const [button, other, found] of [["map-folders", "folders", { path: "src", units: [], arrows: [], new_against: [], unplaced: [], compared: true, cut: false }], ["map-improve", "improve", { functions: [], files: [], uses: [], unplaced: [], cut: false }]]) {
  click("map-steps");
  const steps = waiting("steps");
  click(button);
  await answer(other, found);
  steps.resolve(answerOf(all()));
  await settle();
  assert.equal(page["map-step"].hidden, true);
  map.leave();
  isCity();
  click(button);
  const slow = waiting(other);
  click("map-steps");
  await answer("steps", answerOf(all()));
  slow.resolve(found);
  await settle();
  isSteps();
  map.leave();
  isCity();
}
click("map-steps");
waiting("steps").reject(new Error("no"));
await settle();
assert.equal(errors.pop(), "no");
isCity();

// Nothing in the change that could be listed, and another project.
click("map-steps");
await answer("steps", answerOf([]));
assert.deepEqual([at(), page["step-next"].hidden, page["step-back"].disabled], ["Nothing changed here", true, true]);
map.leave();
map.give("/work/demo", "branch", change, true);
await answer("steps", answerOf([run]));
rowOf("run").firstChild["on click"]();
assert.equal(page["step-note"].value, "mine");
map.show("/work/other");
assert.equal(page["map-step"].hidden, true);
await answer("map", city);
map.give("/work/other", "branch", change, true);
await answer("steps", answerOf([run]));
assert.deepEqual([page["step-note"].value, text("map-sum")], ["", "0 of 1 block seen."]);

// Next goes on from here, and to what was left out at the end.
await refresh(answerOf(all()));
rowOf("x").firstChild["on click"]();
click("step-next");
assert.equal(at(), "4. The whole file");
click("step-next");
assert.equal(at(), "1. old");

// The numbers in the lines are those of now, though the text is the same.
await refresh(answerOf(all().map((step) => ({ ...step, line: 40, hunks: step.hunks.map((one) => ({ ...one, lines: one.lines.map(([kind, was, now, line]) => [kind, was && 40, now && 40, line]) })) }))));
assert.match(text("step-diff"), /40/);

// A note whose block is gone stays in the field while it is written, and in the hand-over after that.
await refresh(answerOf(all()));
rowOf("run").firstChild["on click"]();
page["step-note"].focus();
type("important");
assert.match(rowOf("run").textContent, /✎/, "at once");
await refresh(answerOf([gone, c, doc]));
assert.deepEqual([at(), page["step-note"].value, document.activeElement === page["step-note"]], ["4. run", "important", true]);
assert.match(text("step-facts"), /No longer in the change/);
assert.match(text("map-sum"), / of 3 blocks/);
type("important words");
assert.equal(text("step-hand"), "Hand over 1 note");
page["map-canvas"].focus();
await refresh(answerOf([gone, c, doc]));
assert.deepEqual([at(), page["step-ask"].hidden, page["step-inside"].hidden], ["4. run", true, true]);
assert.ok(items().some((item) => item.textContent === "Your notes on what is gone (1)"));
assert.match(text("map-sum"), / of 3 blocks/);
while (!page["step-next"].hidden) {
  click("step-next");
  assert.notEqual(at(), "4. run");
}
assert.equal(at(), "That was all", "what is gone need not be looked at");
assert.equal(text("step-hand"), "Hand over 1 note");
click("step-hand");
assert.match(question, /- run in src\/app\/a\.py, line 4 \(no longer in the change\): important words\n/);
await refresh(answerOf(all()));
rowOf("run").firstChild["on click"]();
assert.equal(page["step-note"].value, "important words");

// One that was never seen is skipped too, and its file is not open for it. An empty field keeps its block.
const unseen = block("src/far/z.py", "far");
await refresh(answerOf([gone, unseen]));
rowOf("far").firstChild["on click"]();
page["step-note"].focus();
await refresh(answerOf([gone]));
assert.equal(at(), "3. far", "after the note that was there before");
type("f");
await refresh(answerOf([gone]));
click("step-back");
click("step-next");
assert.equal(at(), "That was all");
assert.throws(() => assert.match(clickOn("far/z.py"), /block/));
rowOf("far").firstChild["on click"]();
type("");

// It can be emptied there, and then it goes. A new file that was committed is still the same block.
await refresh(answerOf([gone, c, doc]));
rowOf("run").firstChild["on click"]();
type("");
assert.equal(page["step-hand"].hidden, true);
await refresh(answerOf([gone, c, doc]));
assert.equal(rowOf("run"), undefined);
rowOf("The whole file").firstChild["on click"]();
type("typo");
await refresh(answerOf([{ ...doc, change: "changed" }]));
assert.deepEqual([page["step-note"].value, items().filter((item) => item.step).length], ["typo", 1]);
type("");
await refresh(answerOf(all()));

// Going on, or writing, drops a file that is on its way. The list moves only when a block is chosen.
let moved = 0;
for (const act of [() => rowOf("x").firstChild["on click"](), () => type("more")]) {
  rowOf("run").firstChild["on click"]();
  page["step-next"].focus();
  click("step-inside");
  assert.equal(document.activeElement, canvas, "the panel hides, so the focus moves");
  act();
  assert.match(text("map-sum"), /blocks seen/);
  await answer("inside", inside);
  isSteps();
}
for (const item of items()) item.scrollIntoView = () => { moved += 1; };
click("step-back");
assert.equal(moved, 1);
await refresh(answerOf(all()));
for (const item of items()) item.scrollIntoView = () => { moved += 1; };
click("map-reload");
await answer("map", city);
assert.equal(moved, 1);
await answer("review", change);
await answer("steps", answerOf(all()));

// The way out of a file stays when the blocks under it go.
rowOf("run").firstChild["on click"]();
click("step-inside");
await answer("inside", { ...inside, path: "src/app/a.py" });
click("map-reload");
await answer("map", city);
assert.match(text("map-sum"), /function/);
map.give("/work/other", "branch", change, true);
await answer("steps", answerOf(all()));
rowOf("run").firstChild["on click"]();
click("step-inside");
await answer("inside", { ...inside, path: "src/app/a.py" });
click("map-reload");
await answer("map", city);
await answer("review", { ...change, source: "branch" });
await answer("inside", { ...inside, path: "src/app/a.py" });
assert.match(text("map-sum"), /function/, "the blocks are read again below the file");
click("map-reload");
await answer("map", city);
await answer("review", { ...change, files: [] });
assert.deepEqual([page["map-step"].hidden, page["map-back"].hidden, text("map-back")], [true, false, "← City"]);
await answer("inside", { ...inside, path: "src/app/a.py" });
assert.deepEqual([page["map-back"].hidden, text("map-back")], [false, "← City"]);
map.leave();
assert.equal(page["map-back"].hidden, true);

// A link that becomes a file is there twice, and each has its own note.
map.give("/work/other", "branch", change, true);
await answer("steps", answerOf([{ ...doc, change: "removed" }, doc]));
type("one");
assert.equal(text("step-hand"), "Hand over 2 notes", "with the one that is no longer in the change");

// Any order of clicks and answers ends in one whole view, and no note is lost or changes its block.
map.show("/work/random");
await answer("map", city);
let seed = 11;
const random = (most) => { seed = (seed * 48271) % 2147483647; return seed % most; };
const open = [];
const push = asked.push.bind(asked);
asked.push = (item) => { open.push(item); return push(item); };
const pool = () => all().filter(() => random(4)).map((step) => (random(5) ? step : { ...step, hunks: [hunk(`v${random(3)}`)] }));
const reply = () => {
  const [item] = open.splice(random(open.length), 1);
  if (item.path === "map") return item.resolve(city);
  if (!random(6)) return item.reject(new Error("busy"));
  const source = new URLSearchParams(item.path.split("?")[1]).get("source");
  if (item.path.startsWith("review")) return item.resolve({ ...change, source });
  item.resolve(item.path.startsWith("steps") ? answerOf(pool(), { source }) : item.path.startsWith("inside") ? inside : item.path.startsWith("impact") ? impact : item.path.startsWith("improve") ? { functions: [], files: [], uses: [], unplaced: [], cut: false } : { path: "src", units: [], arrows: [], new_against: [], unplaced: [], compared: true, cut: false });
};
const wrote = new Map(); // what was typed last for each change and block
let showing = ""; // whose changes were handed over last
const visible = (id) => !page[id].hidden;
const blockNow = () => `${text("step-name").replace(/^\d+\. /, "")} ${text("step-facts").replace(/[.:].*/, "")}`;
let written = 0;
const actions = [
  ...["map-steps", "map-folders", "map-improve"].map((id) => () => visible(id) && click(id)),
  ...["step-next", "step-next", "step-back", "step-inside"].map((id) => () => visible("map-step") && visible(id) && !page[id].disabled && click(id)),
  () => { if (visible("map-step") && visible("step-note")) { page["step-note"].focus(); type(`n${(written += 1)}`); wrote.set(`${showing} ${blockNow()}`, `n${written}`); } },
  () => click("map-reload"),
  () => map.leave(),
  () => { showing = ["branch", "changes"][random(2)]; map.give("/work/random", showing, { ...change, source: showing }, Boolean(random(2))); },
  () => { const buttons = items().map((item) => item.firstChild).filter((node) => node?.["on click"]); if (buttons.length) buttons[random(buttons.length)]["on click"](); },
];
const ways = new Set();
for (let round = 0; round < 700; round += 1) {
  for (let step = 0; step < 14; step += 1) {
    if (open.length && random(2)) reply();
    else actions[random(actions.length)]();
    await settle();
    if (visible("map-step") && visible("step-note")) assert.equal(page["step-note"].value, wrote.get(`${showing} ${blockNow()}`) || "", `round ${round}`);
  }
  while (open.length) { reply(); await settle(); }
  const label = canvas.attributes["aria-label"];
  const what = /to improve/.test(label) ? "work" : /is a folder/.test(label) ? "folder" : /is a function/.test(label) ? "part" : /this block/.test(label) ? "step" : "city";
  assert.equal(visible("map-step"), what === "step", `round ${round}`);
  assert.equal(visible("map-back"), what !== "city", `round ${round}`);
  assert.equal(visible("map-folders"), what === "city", `round ${round}`);
  if (["work", "folder", "step"].includes(what)) assert.ok(visible(`map-by-${what}`), `round ${round}`);
  ways.add(`${what} ${text("map-back")}`);
  if (what === "step" && wrote.size) {
    const all = [...wrote].filter(([key]) => key.startsWith(`${showing} `)).length;
    assert.equal(visible("step-hand") ? Number(text("step-hand").match(/\d+/)[0]) : 0, all, `round ${round}`);
  }
}
assert.ok(["step ← City", "part ← Steps", "part ← City", "folder ← City", "work ← City"].every((one) => ways.has(one)), [...ways].join());

// Documents alone have no city, but blocks. Without any answer there is nothing to go through.
map.show("/work/docs");
canvas.width = 1;
await answer("map", { ...city, files: [] });
assert.match(text("map-note"), /no code files/);
map.give("/work/docs", "branch", change, true);
await answer("steps", answerOf([doc]));
assert.deepEqual([page["map-body"].hidden, page["map-step"].hidden], [false, false]);
assert.equal(canvas.width, 900, "nothing of the other project's city stays");
map.leave();
assert.deepEqual([page["map-body"].hidden, page["map-step"].hidden], [true, true]);
map.show("/work/other");
await answer("map", city);
map.give("/work/other", "branch", change, true);
await answer("steps", answerOf(all()));
click("map-reload");
waiting("map").reject(new Error("gone"));
await settle();
assert.equal(page["map-steps"].disabled, true);
await answer("review", { ...change, files: [] });
assert.equal(map.leave(), false);
console.log("steps checks passed");
