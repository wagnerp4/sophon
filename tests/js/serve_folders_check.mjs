// Checks the folders in the Map view: the words, the blocks, the lists and the ways in and back.
import assert from "node:assert/strict";
import { farthestFirst } from "../../src/cli/serve/static/js/city.js";
import { AGAINST, NEW, arrowFacts, arrowLabel, arrowQuestion, foldersNotes, foldersSummary, rows as layout, unitFacts, unitLabel, unitQuestion } from "../../src/cli/serve/static/js/folders.js";
import { createMap } from "../../src/cli/serve/static/js/map.js";
import { fakePage, settle } from "./fake_page.mjs";

const unit = (name, layer, more = {}) => ({ name, layer, files: 3, changed: 0, inner: false, ...more });
const arrow = (user, used, more = {}) => ({ user, used, count: 1, against: false, new: false, folder: "src", places: [[`src/${user}/a.py`, "run", `src/${used}/b.py`, "save"]], ...more });
const data = (more = {}) => ({ path: "src", units: [unit("app", 0, { files: 9, inner: true }), unit("", 1), unit("base", 1)], arrows: [arrow("app", "base", { count: 1200 }), arrow("app", "")], new_against: [], unplaced: [], compared: false, cut: false, ...more });

// Words.
assert.deepEqual([unitLabel("a\u202e", "src"), unitLabel("", "src/cli"), unitLabel("", "")], ["a\\u202e", "Files in cli", "Files in the project"]);
assert.equal(arrowLabel(arrow("app", "")), "app → Files in src");
assert.deepEqual(arrowFacts(arrow("a", "b", { count: 1200, against: true, new: true })), ["1,200 uses", "Against the way of the other uses: it closes a circle", "New in this change"]);
assert.deepEqual(arrowFacts(arrow("a", "b")), ["1 use"]);
assert.deepEqual(unitFacts(unit("base", 1, { changed: 2 }), data().arrows), ["3 files", "2 changed", "Uses 0 beside it, 1 uses it"]);
assert.equal(foldersSummary(data()), "src: 3 folders, 2 links between them, 0 against the others.");
assert.match(foldersSummary(data({ compared: true })), /adds none against the others\.$/);
assert.match(foldersSummary(data({ compared: true, new_against: [arrow("a", "b")] })), /adds 1 against the others\.$/);
for (const more of [{ cut: true }, { unplaced: ["x"] }]) {
  assert.match(foldersSummary(data(more)), /Not everything was followed\.$/);
  assert.equal(foldersNotes(data(more), "").length, 2);
}
assert.match(foldersNotes(data(), "pr:7")[0], /new are not named/);
assert.equal(foldersNotes(data({ compared: true }), "pr:7").length, 1);
assert.equal(foldersNotes(data(), "").length, 1);

// Questions name the code and attach no file.
assert.equal(arrowQuestion(arrow("base", "app", { against: true, new: true }), "pr:7"), "Pull request #7 makes src/base use src/app, for example run in src/base/a.py uses save of src/app/b.py. This closes a circle between folders. Say whether that is a problem here and what the smallest fix would be.");
assert.match(arrowQuestion(arrow("@a", "b", { folder: "", places: [["@a/x.py", "", "b/y.py", "save"]] }), ""), /^\\u0040a uses b, for example \\u0040a\/x\.py uses save of b\/y\.py\./);
assert.match(arrowQuestion(arrow("app", ""), "branch"), /^src\/app uses the files directly in src, .* belongs there\.$/);
assert.match(arrowQuestion(arrow("a", "b", { new: true }), "changes"), /^My uncommitted change makes/);
assert.match(unitQuestion(unit("app", 0), "src"), /^Look at the folder src\/app and/);
assert.match(unitQuestion(unit("", 0), ""), /^Look at the files directly in the project folder and/);

// Layers stand one before the other, on the ground, apart from each other, and all are drawn.
const many = Array.from({ length: 23 }, (_, at) => unit(`u${at}`, Math.floor(at / 4), { files: 1 + at * at }));
for (const units of [many, [unit("one", 0)], data().units]) {
  const city = layout(units, []);
  assert.deepEqual(city.blocks.map((block) => block.file), units);
  for (const a of city.blocks) {
    assert.ok(a.x >= -50 && a.y >= -50 && a.x + a.w <= 50 && a.y + a.h <= 50 && a.w > 0);
    for (const b of city.blocks) {
      if (a.file.layer < b.file.layer) assert.ok(a.y + a.h < b.y);
      else if (a !== b && a.file.layer === b.file.layer) assert.ok(a.x + a.w < b.x || b.x + b.w < a.x || a.y + a.h < b.y || b.y + b.h < a.y);
    }
  }
  const drawn = [];
  farthestFirst(city.root, 0.35, (_ground, block) => block && drawn.push(block.file));
  assert.deepEqual(new Set(drawn), new Set(units));
  assert.equal(drawn[0].layer, 0, "the top one is the farthest");
}
// A layer is one row while there is room. Else its rows stand closer to each other than to the next layer.
const linesOf = (units) => [...new Set(layout(units, []).blocks.map((block) => Math.round((block.y + block.h / 2) * 100) / 100))];
assert.equal(linesOf([1, 4, 1].flatMap((amount, layer) => Array.from({ length: amount }, (_, at) => unit(`u${layer}${at}`, layer)))).length, 3);
const [one, two, three] = linesOf([...Array.from({ length: 18 }, (_, at) => unit(`u${at}`, 0)), unit("low", 1)]).slice(-3);
assert.ok(three - two > 1.5 * (two - one));
// Several rows for a layer never make the blocks smaller than one would.
const uneven = [11, 2, 3, 5, 3, 1, 6, 4, 1, 4, 2, 4].flatMap((amount, layer) => Array.from({ length: amount }, (_, at) => unit(`u${layer}.${at}`, layer)));
assert.ok(layout(uneven, []).blocks[0].w > 5.4);
// Many in one layer stay large enough to click: about 7 pixels are 1 of the ground in a small window.
for (const [amount, least] of [[20, 8], [50, 6], [200, 4]]) assert.ok(layout(Array.from({ length: amount }, (_, at) => unit(`u${at}`, 0)), []).blocks[0].w > least, `${amount}`);
assert.ok(layout(data().units, data().arrows).blocks[2].tall > layout(data().units, data().arrows).blocks[1].tall);

// The view.
const { page } = fakePage();
const asked = [];
const errors = [];
let question = "";
const map = createMap({ get: (path) => new Promise((resolve, reject) => asked.push({ path, resolve, reject })), ask: (text) => { question = text; }, open() {}, report: (error) => errors.push(error.message) });
const strokes = [];
const at = {};
const pen = new Proxy({}, {
  get: (_t, name) => ({ measureText: () => ({ width: 1 }), quadraticCurveTo: () => strokes.push(at.strokeStyle) })[name] || (() => {}),
  set: (_t, name, value) => { at[name] = value; return true; },
});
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
const answer = async (value) => { asked.at(-1).resolve(value); await settle(); };
const last = () => asked.at(-1).path;
const city = { name: "demo", folder: "", since: "x", cut: false, files: [["src/a.py", 500, 5, 1, false]] };

map.show("/work/demo");
await answer(city);
assert.equal(page["map-folders"].hidden, false);
click("map-folders");
assert.equal(document.activeElement, page["map-canvas"], "the button hides, so the focus moves");
assert.equal(last(), "folders?source=");
await answer(data({ arrows: [arrow("app", "base"), arrow("base", "app", { against: true, count: 7 })] }));
assert.deepEqual([page["map-folders"].hidden, page["map-back"].hidden, page["map-by-folder"].hidden, page["map-by-color"].hidden, text("map-back")], [true, false, false, true, "← City"]);
assert.match(page["map-canvas"].attributes["aria-label"], /every block is a folder/);
assert.deepEqual(headings(), ["Against the others (1)", "From the top down (3)"]);
assert.ok(strokes.includes(AGAINST) && !strokes.includes(NEW));

// A folder: what it uses and who uses it. A use: the code it comes from.
press("app");
assert.deepEqual([text("map-card-name"), page["map-inside"].hidden, page["map-inside"].textContent, headings()], ["app", false, "Open this folder", ["Uses (1)", "Used by (1)"]]);
click("map-ask");
assert.match(question, /the folder src\/app/);
press("base → app");
assert.deepEqual([text("map-card-name"), page["map-inside"].hidden, headings()], ["base → app", true, ["Where (7)"]]);
assert.ok(row("and 6 more"));
click("map-ask");
assert.match(question, /^src\/base uses src\/app, .*circle/);

// A place opens the file, and back from it the folders are as they were.
press("run uses save");
assert.equal(last(), "inside?path=src%2Fbase%2Fa.py&source=");
await answer({ path: "src/base/a.py", lines: 3, parts: [{ name: "run", kind: "function", line: 1, lines: 2, complexity: 1, users: 0, tests: 0, tested: true, change: "", used_by: [] }], links: [], removed: [], cut: false, fits: true, unplaced: [] });
assert.deepEqual([text("map-back"), text("map-card-name"), page["map-by-folder"].hidden, page["map-folders"].hidden, page["map-ground"].textContent], ["← Folders", "run", true, true, "Ground: lines"]);
click("map-ask");
assert.match(question, /^Read run in/);
assert.equal(map.leave(), true);
assert.deepEqual([text("map-back"), text("map-card-name"), page["map-ground"].textContent], ["← City", "base → app", "Ground: files"]);
press("← All folders");
assert.equal(page["map-card"].hidden, true);

// Into a folder and back, which chooses it.
press("app");
click("map-inside");
assert.equal(last(), "folders?source=&path=src%2Fapp");
await answer(data({ path: "src/app", units: [unit("", 0)], arrows: [] }));
assert.equal(text("map-back"), "← src");
assert.equal(map.leave(), true);
assert.equal(last(), "folders?source=&path=src");
await answer(data());
assert.deepEqual([text("map-back"), text("map-card-name")], ["← City", "app"]);

// An error in there leaves what shows.
click("map-inside");
asked.at(-1).reject(new Error("busy"));
await settle();
assert.deepEqual([errors.pop(), text("map-sum")], ["busy", foldersSummary(data())]);

// Changes: the folders are read again with them, and what they add stands first, also from elsewhere.
map.leave();
assert.deepEqual([page["map-back"].hidden, page["map-by-folder"].hidden, page["map-by-color"].hidden, text("map-list-name"), text("map-ground")], [true, true, false, "Look at first", "Ground: lines"]);
assert.equal(page["map-folders"].hidden, false);
assert.equal(map.leave(), false);
map.give("/work/demo", "pr:7", { title: "#7", cut: false, files: [{ path: "src/a.py", old_path: "", added: 1, removed: 1, status: "changed", note: "", hunks: [] }] });
await answer({ touched: 0, uses: [], far: [], untested: [], unplaced: [], cut: false });
click("map-folders");
assert.equal(last(), "folders?source=pr%3A7");
const far = arrow("one", "two", { folder: "src/app", against: true, new: true });
const near = arrow("base", "app", { against: true, new: true });
strokes.length = 0;
await answer(data({ compared: true, arrows: [near, arrow("app", "base"), arrow("app", "", { new: true })], new_against: [near, far] }));
assert.deepEqual(headings(), ["New, and against the others (2)", "New (1)", "From the top down (3)"]);
assert.ok(strokes.includes(NEW));
press("one → two");
assert.equal(last(), "folders?source=pr%3A7&path=src%2Fapp");
await answer(data({ path: "src/app", units: [unit("one", 0), unit("two", 1)], arrows: [far], compared: true, new_against: [near, far] }));
assert.equal(text("map-card-name"), "one → two");
press("← All folders");
press("base → app");
await answer(data({ compared: true, arrows: [near], new_against: [near, far] }));
assert.equal(text("map-card-name"), "base → app");

// Refresh keeps the place and what is chosen. The top of the checkout has a name of its own.
click("map-reload");
asked.at(-2).resolve(city);
asked.at(-1).resolve({ title: "#7", cut: false, files: [] });
await settle();
assert.equal(last(), "folders?source=pr%3A7&path=src");
const top = arrow("p", "q", { folder: "", against: true, new: true });
await answer(data({ arrows: [near], new_against: [top] }));
assert.equal(text("map-card-name"), "base → app");
press("← All folders");

press("p → q");
assert.equal(last(), "folders?source=pr%3A7&path=.");
await answer(data({ path: "", units: [unit("p", 0), unit("q", 1)], arrows: [top], new_against: [top] }));
assert.deepEqual([text("map-back"), text("map-card-name")], ["← City", "p → q"]);

// Changes from the Review view show in the city.
map.give("/work/demo", "", null);
assert.deepEqual([page["map-back"].hidden, page["map-folders"].hidden], [true, false]);

// Refresh without changes reads the folders too.
click("map-folders");
await answer(data());
click("map-reload");
assert.deepEqual(asked.slice(-2).map((item) => item.path), ["map", "folders?source=&path=src"]);
asked.at(-2).resolve(city);
await answer(data());
assert.equal(text("map-back"), "← City");

// Going back before the answer: it is too late. Another project: nothing of this one stays.
click("map-back");
click("map-folders");
const late = asked.at(-1);
map.leave();
late.resolve(data());
await settle();
assert.equal(page["map-back"].hidden, true);
click("map-folders");
await answer(data({ path: "", units: [unit("a", 0)], arrows: [], new_against: [arrow("x", "y", { folder: "lib", against: true, new: true })], compared: true }));
const before = asked.length;
map.show("/work/other");
assert.deepEqual([asked.length, last()], [before + 1, "map"], "the other project is not asked for this folder");
await answer(city);
assert.deepEqual([page["map-back"].hidden, page["map-folders"].hidden, page["map-card"].hidden], [true, false, true]);

// Answers that come in another order than they were asked for. What shows belongs together: the
// drawing, the list, the card, the way back.
const fileData = { path: "src/base/a.py", lines: 3, parts: [{ name: "run", kind: "function", line: 1, lines: 2, complexity: 1, users: 0, tests: 0, tested: true, change: "", used_by: [] }], links: [], removed: [], cut: false, fits: true, unplaced: [] };
const label = () => page["map-canvas"].attributes["aria-label"];
const shows = () => (/block is a function/.test(label()) ? "file" : /block is a folder/.test(label()) ? "folders" : "city");
const isWhole = (what, back) => {
  const isFile = what === "file";
  assert.equal(shows(), what);
  assert.equal(page["map-back"].hidden, what === "city");
  if (back) assert.equal(text("map-back"), back);
  assert.equal(page["map-by-folder"].hidden, what !== "folders");
  assert.equal(page["map-folders"].hidden, what !== "city");
  assert.equal(text("map-ground"), what === "folders" ? "Ground: files" : "Ground: lines");
  assert.match(text("map-sum"), isFile ? /function/ : what === "folders" ? /between them/ : /files?[,.]/);
  if (isFile) assert.ok(["run", "Functions"].includes(text("map-list-name")));
};
const waiting = (start) => asked.findLast((item) => item.path.startsWith(start));
const settleWith = async (start, value) => { waiting(start).resolve(value); await settle(); };
const both = [arrow("app", "base"), arrow("base", "app", { against: true })];
const openFile = async () => {
  click("map-folders");
  await answer(data({ arrows: both }));
  press("base → app");
  press("run uses");
  await answer(fileData);
  isWhole("file", "← Folders");
};
await openFile();
for (const fails of [false, true]) {
  click("map-reload"); // the folders answer last
  await settleWith("map", city);
  await settleWith("inside", fileData);
  if (fails) waiting("folders").reject(new Error("busy"));
  else waiting("folders").resolve(data({ arrows: both }));
  await settle();
  isWhole("file", "← Folders");
}
assert.equal(errors.pop(), "busy");
map.leave();
isWhole("folders", "← City");
assert.equal(text("map-card-name"), "base → app");
map.leave();
isWhole("city");

// With other changes the folders cannot be read: they close under the file, which then leads to the city.
await openFile();
const holder = { appendChild: (made) => { page.menu = Object.assign(made, { remove: () => { page.menu = undefined; } }); } };
const byId = document.getElementById;
document.getElementById = (id) => (id === "menu" ? page.menu || null : byId(id));
page["map-source"].parentElement = holder;
click("map-source");
const branch = page.menu.children.find((item) => /branch/i.test(item.textContent));
assert.ok(branch);
branch["on click"]();
await settle();
await settleWith("review", { title: "My branch", cut: false, files: [] });
await settleWith("inside", fileData);
waiting("folders").reject(new Error("busy"));
await settle();
assert.equal(errors.pop(), "busy");
isWhole("file", "← City");
map.leave();
isWhole("city");
map.give("/work/other", "", null);

// The folders, then a file before they answer: both arrive, the file on top. The other way round the
// file is dropped, because the last click counts.
press("src/a.py");
click("map-folders");
click("map-inside");
await settleWith("folders", data());
await settleWith("inside", fileData);
isWhole("file", "← Folders");
map.leave();
map.leave();
press("src/a.py");
click("map-folders");
click("map-inside");
await settleWith("inside", fileData);
isWhole("file", "← City");
await settleWith("folders", data());
isWhole("file", "← Folders");
map.leave();
map.leave();
click("map-inside");
click("map-folders");
await settleWith("folders", data());
await settleWith("inside", fileData);
isWhole("folders", "← City");

// A choice made while the folders are read again stays, and so do the place in the list and the focus.
click("map-reload");
press("base");
page["map-files"].scrollTop = 40;
row("← All folders").firstChild.focus();
const focused = document.activeElement;
await settleWith("map", city);
assert.equal(page["map-files"].scrollTop, 40, "the city read again leaves the list of the folders");
await settleWith("folders", data());
assert.deepEqual([text("map-card-name"), page["map-files"].scrollTop], ["base", 40]);
assert.notEqual(document.activeElement, focused, "the list is a new one");
assert.equal(document.activeElement, row("← All folders").firstChild);
press("← All folders");
row("base").firstChild.focus();
click("map-reload");
await settleWith("map", city);
await settleWith("folders", data());
assert.equal(document.activeElement, row("base").firstChild);

// Another folder asked for after a file: the file is dropped.
press("app");
press("app → base");
press("run uses");
press("← All folders");
press("app");
click("map-inside");
await settleWith("folders", data({ path: "src/app" }));
await settleWith("inside", fileData);
isWhole("folders", "← src");
map.leave();
await settleWith("folders", data());
map.leave();
isWhole("city");

// Changes chosen a moment ago count for the folder that opens next, also when they are none.
const choose = (name) => {
  click("map-source");
  page.menu.children.find((item) => item["on click"] && item.textContent.startsWith(name))["on click"]();
};
const review = { title: "Mine", cut: false, files: [] };
click("map-folders");
await settleWith("folders", data({ arrows: both }));
press("app");
choose("Uncommitted");
await settleWith("review", review);
click("map-inside");
assert.equal(last(), "folders?source=changes&path=src%2Fapp");
await settleWith("folders", data({ path: "src/app", compared: true, arrows: both }));
choose("No changes");
map.leave();
assert.equal(last(), "folders?source=&path=src");
await settleWith("folders", data({ arrows: both }));
// The same for a file that is opened from another one.
press("← All folders");
press("base → app");
press("run uses");
await answer({ ...fileData, parts: [{ ...fileData.parts[0], users: 1, used_by: [["src/x.py", "far", true]] }] });
choose("Uncommitted");
await settleWith("review", review);
press("far");
assert.equal(last(), "inside?path=src%2Fx.py&source=changes");
await answer({ ...fileData, path: "src/x.py" });
choose("No changes");
await settle();
for (const item of asked.slice(-2)) item.resolve(item.path.startsWith("inside") ? fileData : data({ arrows: both }));
await settle();
map.leave();
map.leave();
isWhole("city");

// Any order of clicks and answers ends in one whole view.
let seed = 7;
const random = (most) => { seed = (seed * 48271) % 2147483647; return seed % most; };
const open = [];
const push = asked.push.bind(asked);
asked.push = (item) => { open.push(item); return push(item); };
const value = (path) => {
  const isLit = !path.includes("source=&") && !path.endsWith("source=");
  if (path === "map") return city;
  if (path.startsWith("review")) return review;
  if (path.startsWith("inside")) return { ...fileData, parts: [{ ...fileData.parts[0], change: isLit ? "changed" : "", used_by: [["src/x.py", "far", true]] }] };
  return data({ arrows: both, compared: isLit, path: path.includes("app") ? "src/app" : "src" });
};
const reply = () => {
  const [item] = open.splice(random(open.length), 1);
  if (random(6)) item.resolve(value(item.path));
  else if (item.path !== "map") item.reject(new Error("busy"));
  else item.resolve(city);
};
const actions = [
  () => page["map-folders"].hidden || click("map-folders"),
  () => page["map-card"].hidden || page["map-inside"].hidden || click("map-inside"),
  () => click("map-reload"),
  () => map.leave(),
  () => {
    click("map-source");
    const rows = page.menu.children.filter((item) => item["on click"] && !/pull/i.test(item.textContent));
    rows[random(rows.length)]["on click"]();
  },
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
  isWhole(shows());
  const isLit = text("map-source") !== "Show changes";
  if (shows() === "folders") assert.equal(/The change adds/.test(text("map-sum")), isLit, `round ${round}`);
  if (shows() === "file") assert.equal(!page["map-by-part"].hidden, isLit, `round ${round}`);
  seen.add(`${shows()} ${isLit}`);
}
assert.equal(seen.size, 6);

console.log("folders checks passed");
