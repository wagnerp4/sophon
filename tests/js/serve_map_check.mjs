// Checks the Map view: the plan of the city, what covers what, and turning and zooming.
// With "question PATH" it prints the question about that file. With a file name it prints the blocks for those files instead, to compare with cli/code_city.py.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { ABOVE, COLORS, MAX_BLOCKS, colorOf, covers, faces, farthestFirst, firstLook, hottest, lens, plan, turned, zoomed } from "../../src/cli/serve/static/js/city.js";
import { changesSummary, litBy } from "../../src/cli/serve/static/js/impact.js";
import { createMap, facts, fileFrom, mapSummary, question } from "../../src/cli/serve/static/js/map.js";
import { fakePage, settle } from "./fake_page.mjs";

if (process.argv[2] === "question") {
  console.log(JSON.stringify(question(process.argv[3])));
  process.exit(0);
}
if (process.argv[2]) {
  const files = JSON.parse(readFileSync(process.argv[2], "utf8")).map(fileFrom);
  const blocks = plan(files, "r").blocks.map((b) => [b.file.path, b.x + 50, b.y + 50, b.w, b.h, b.tall, colorOf(b.file.complexity)]);
  console.log(JSON.stringify(blocks));
  process.exit(0);
}

const file = (path, lines = 100, commits = 1, complexity = 1, estimated = false) => ({ path, lines, commits, complexity, estimated });

// Every name keeps its own block, also names that objects treat specially.
const odd = ["__proto__/constructor", "__proto__/a.py", "toString", `${"d/".repeat(3000)}x.py`, "a", "a/b.py"].map((path) => file(path));
assert.equal(plan(odd, "r").blocks.length, odd.length);
assert.deepEqual(plan([], "r").blocks, []);
assert.equal(plan(Array.from({ length: MAX_BLOCKS + 5 }, (_, at) => file(`f${at}.py`, at)), "r").blocks.length, MAX_BLOCKS);
assert.equal(plan(Array.from({ length: MAX_BLOCKS + 5 }, (_, at) => file(`f${at}.py`, at)), "r").blocks.some((b) => b.file.lines < 5), false);
assert.deepEqual([1, 3, 49, 50, 900].map(colorOf), [COLORS[0], COLORS[1], COLORS[5], COLORS[6], COLORS[6]]);
assert.deepEqual(hottest([file("b", 1, 1, 4), file("a", 1, 1, 4), file("c", 1, 5, 1)]).map((f) => f.path), ["c", "a", "b"]);

// From every side: a block is drawn after the blocks behind it, and its roof is found by a click.
const many = Array.from({ length: 40 }, (_, at) => file(`d${at % 5}/f${at}.py`, 30 + ((at * 37) % 400), at % 7));
const city = plan(many, "r");
for (let turn = 0; turn < 24; turn += 1) {
  const look = turned(firstLook(), turn * 0.27 - 3, 0);
  const at = lens(look, 900, 600);
  const drawn = [];
  const grounds = new Set();
  farthestFirst(city.root, look.yaw, (ground, block) => {
    if (ground) return void grounds.add(ground.name);
    assert.ok(grounds.has(block.file.path.split("/")[0]), "a folder's ground lies under its blocks");
    drawn.push(block);
  });
  assert.equal(drawn.length, many.length);
  const [sin, cos] = [Math.sin(look.yaw), Math.cos(look.yaw)];
  drawn.forEach((late, index) => {
    for (const early of drawn.slice(0, index)) {
      // "early" must not stand wholly in front of "late" on both axes.
      const nearerX = sin > 0 ? early.x >= late.x + late.w : early.x + early.w <= late.x;
      const nearerY = cos > 0 ? early.y >= late.y + late.h : early.y + early.h <= late.y;
      assert.equal(nearerX && nearerY, false, `${early.file.path} covers ${late.file.path} at ${look.yaw}`);
    }
    const roof = faces(late, look, at).at(-1)[0];
    const middle = at(late.x + late.w / 2, late.y + late.h / 2, late.tall);
    assert.equal(covers(roof, ...middle), true);
    assert.equal(covers(roof, -5000, middle[1]), false);
  });
}

// Zooming keeps what is under the pointer; limits hold; from above only roofs show.
{
  const look = firstLook();
  const before = lens(look, 900, 600)(10, -20, 0);
  const near = zoomed(look, 2, before[0] - 450, before[1] - 300);
  const base = (l) => lens(l, 900, 600)(10, -20, 0);
  assert.ok(Math.abs(base(near)[0] - before[0]) < 1e-6);
  assert.ok(Math.abs(base(near)[1] - before[1]) < 1e-6);
  const flat = lens({ ...look, yaw: 0 }, 900, 600);
  assert.ok(flat(9, 0)[0] > flat(0, 0)[0] && flat(0, 9)[1] > flat(0, 0)[1] && flat(0, 0, 9)[1] < flat(0, 0)[1]);
  // Turned by nothing, only the side towards the viewer and the roof show: no point of it is higher than the roof's.
  const front = faces({ x: 0, y: 0, w: 4, h: 4, tall: 5 }, { ...look, yaw: 0 }, flat);
  assert.deepEqual(front.map(([points]) => points[0]), [flat(4, 4), flat(0, 0, 5)]);
  assert.equal(turned(look, 0, -99).pitch, 0.25);
  const quarter = lens({ ...look, yaw: Math.PI / 2 }, 900, 600);
  assert.ok(quarter(9, 0)[1] > quarter(0, 0)[1] && quarter(0, 9)[0] < quarter(0, 0)[0]);
  assert.equal(zoomed(look, 1e9).zoom, 12);
  assert.equal(zoomed(look, 0).zoom, 0.6);
  const above = turned(look, 0, 99);
  assert.equal(above.pitch, ABOVE);
  assert.equal(faces(city.blocks[0], above, lens(above, 900, 600)).length, 1);
}

assert.equal(facts(file("a", 1, 1200, 7, true)), "1 line, 1,200 commits, complexity ~7");
assert.equal(mapSummary([file("a", 1)], true), "1 file, 1 line. Not everything was read.");

// Changes find their files: by the new name first, else by the old one, also when the city is one folder.
{
  const change = (path, old_path = "") => ({ path, old_path, added: 2, removed: 1 });
  const names = (lit) => [...lit].map(([f, at]) => [f.path, at]);
  const files = ["a.py", "b.py", "old.py", "__proto__"].map((path) => file(path));
  assert.deepEqual(names(litBy([change("README.md"), change("b.py"), change("new.py", "old.py"), change("__proto__")], files, "")), [["b.py", 1], ["__proto__", 3], ["old.py", 2]]);
  assert.deepEqual(names(litBy([change("b.py", "a.py"), change("a.py")], files, "")), [["b.py", 0], ["a.py", 1]]);
  assert.deepEqual(names(litBy([change("new.py", "a.py"), change("c.py", "a.py")], files, "")), [["a.py", 0]]);
  assert.deepEqual(names(litBy([change("b.py", "a.py")], files, "")), [["b.py", 0]]);
  assert.deepEqual(names(litBy([change("a.py"), change("src/b.py"), change("src2/a.py")], files, "src")), [["b.py", 1]]);
  const data = { cut: false, files: [change("a.py"), change("README.md")] };
  assert.equal(changesSummary(data, litBy(data.files, files, "")), "2 files, +4 −2. 1 not in the city.");
  assert.equal(changesSummary({ ...data, files: [change("a.py")] }, new Map([[files[0], 0]])), "1 file, +2 −1.");
}

// The view: one reading at a time, errors in words, hidden characters shown, one reading per project.
{
  const { page, node } = fakePage();
  const heard = {};
  const answers = [];
  const opened = [];
  const reported = [];
  const map = createMap({ open: (...given) => opened.push(given), report: (error) => reported.push(error.message), get: (path) => new Promise((resolve, reject) => (path.startsWith("impact") ? [] : answers).push({ path, resolve, reject })), ask: (text) => { heard.ask = text; } });
  const found = { name: "demo", since: "12 months ago", cut: false, files: [["a\u202eb.py", 10, 2, 3, false]] };
  map.start();
  map.show("/work/demo");
  map.show("/work/demo");
  assert.equal(answers.length, 1);
  assert.match(page["map-note"].textContent, /Reading the code/);
  answers[0].reject(new Error("no git"));
  await settle();
  assert.equal(page["map-note"].textContent, "no git");
  map.show("/work/demo");
  answers[1].resolve(found);
  await settle();
  assert.equal(page["map-body"].hidden, false);
  assert.equal(page["map-files"].textContent.includes("\u202e"), false);
  page["map-files"].children[0].firstChild["on click"]();
  assert.equal(page["map-card-name"].textContent, "a\\u202eb.py");
  page["map-ask"]["on click"]();
  assert.match(heard.ask, /^Read a\\u202eb\.py and/);
  map.show("/work/demo");
  assert.equal(answers.length, 2);
  // Pointer and keys, on a canvas of 900 x 600. The block is found where the lens puts its roof.
  const canvas = page["map-canvas"];
  const spots = [];
  const pen = new Proxy({}, { get: (_t, name) => (name === "measureText" ? () => ({ width: 30 }) : name === "fillText" ? (text, x, y) => spots.push([text, x, y]) : () => {}), set: () => true });
  Object.assign(canvas, { clientWidth: 900, clientHeight: 600, getContext: () => pen, setPointerCapture() {} });
  globalThis.devicePixelRatio = 1;
  globalThis.getComputedStyle = () => ({ fontFamily: "x" });
  Object.assign(page["map-tip"] ||= node(), { offsetWidth: 10, offsetHeight: 10 });
  const drawnAt = (act) => { spots.length = 0; act?.(); return spots.at(-1)?.slice(1).map(Math.round); };
  const start = drawnAt(() => map.show("/work/demo"));
  const press = (key) => canvas["on keydown"]({ key, preventDefault() {} });
  const mouse = (type, x, y, more = {}) => canvas[`on pointer${type}`]({ button: 0, clientX: x, clientY: y, offsetX: x, offsetY: y, ...more });
  map.show("/work/demo");
  mouse("down", 5, 5); mouse("up", 5, 5);
  assert.equal(page["map-card"].hidden, true);
  mouse("down", ...start); mouse("move", start[0] + 2, start[1]); mouse("up", ...start);
  assert.equal(page["map-card"].hidden, false, "a click that moves a little still picks");
  mouse("down", 5, 5); mouse("up", 5, 5);
  assert.equal(page["map-card"].hidden, true);
  const moved = drawnAt(() => { mouse("down", 0, 0); mouse("move", 40, 30, { shiftKey: true }); mouse("up", 40, 30); });
  assert.deepEqual(moved, [start[0] + 40, start[1] + 30]);
  assert.notDeepEqual(drawnAt(() => press("+")), moved);
  assert.deepEqual(drawnAt(() => press("-")), moved);
  page["map-above"]["on click"]();
  assert.equal(page["map-above"].attributes["aria-pressed"], "true");
  assert.deepEqual(drawnAt(() => page["map-above"]["on click"]()), start);
  canvas.clientWidth = 0;
  page["map-reload"]["on click"]();
  assert.equal(page["map-reload"].textContent, "Reading…");
  answers[2].resolve({ ...found, files: [] });
  await settle();
  assert.equal(page["map-reload"].textContent, "Refresh");
  assert.match(page["map-note"].textContent, /no code files/);
  assert.equal(page["map-card"].hidden, true);
  // Another project while the first is still being read: the first answer must not stay.
  map.show("/work/demo");
  page["map-reload"]["on click"]();
  answers[3].resolve(found);
  await settle();
  page["map-reload"]["on click"]();
  map.show("/work/other");
  assert.equal(answers[4].path, "map");
  answers[4].resolve(found);
  await settle();
  assert.equal(answers.length, 6);
  assert.equal(page["map-files"].textContent.includes("eb.py"), false); // the late answer is not shown
  answers[5].resolve({ ...found, files: [["other.py", 1, 1, 1, false]] });
  await settle();
  assert.match(page["map-files"].textContent, /other\.py/);
  await changesInTheView({ page, canvas, answers, opened, reported, map, mouse, found });
}

// Changed files light up, shine through what is in front of them, and open their diff.
async function changesInTheView({ page, canvas, answers, opened, reported, map, mouse, found }) {
  const color = { fills: [], alpha: 1, fill: "", lines: [] };
  const spots = new Map();
  const pen = new Proxy({}, {
    get: (_t, name) => (name === "measureText" ? () => ({ width: 1 }) : name === "fillText" ? (text, x, y) => spots.set(text, [x, y]) : name === "fill" ? () => color.fills.push([color.fill, color.alpha]) : () => {}),
    set: (_t, name, value) => { if (name === "fillStyle") color.fill = value; if (name === "strokeStyle") color.lines.push(value); if (name === "globalAlpha") color.alpha = value; return true; },
  });
  Object.assign(canvas, { clientWidth: 900, getContext: () => pen });
  const paint = (act) => { color.fills.length = color.lines.length = 0; spots.clear(); act(); return new Set(color.fills.map(([fill, alpha]) => `${fill} ${alpha}`)); };
  const menu = (row) => {
    page["map-source"].parentElement = { appendChild: (made) => { page.menu = Object.assign(made, { remove: () => { page.menu = undefined; } }); } };
    page["map-source"].focus = () => {};
    page["map-source"]["on click"]();
    const rows = page.menu.children.filter((item) => item["on click"]);
    rows[row]["on click"]();
  };
  const plain = document.getElementById;
  document.getElementById = (id) => (id === "menu" ? page.menu || null : plain(id));
  const create = document.createElement;
  document.createElement = () => Object.assign(create(), { querySelector: () => null });

  const change = (path, added = 1) => ({ path, old_path: "", added, removed: 0, status: "changed", note: "", hunks: [] });
  // The low changed file stands behind a tower, in a folder of the checkout.
  const files = [["tower.py", 500, 90, 9, false], ["low.py", 500, 0, 9, false]];
  page["map-reload"]["on click"]();
  answers.at(-1).resolve({ ...found, folder: "src", files });
  await settle();
  assert.equal(page["map-list-name"].textContent, "Look at first");
  menu(1);
  assert.equal(answers.at(-1).path, "review?source=changes");
  const data = { title: "a\u202eb", cut: false, files: [change("README.md"), change("src/low.py", 9)] };
  answers.at(-1).resolve(data);
  const drawn = await new Promise((resolve) => { color.fills.length = 0; settle().then(() => resolve(color.fills.map(([fill, alpha]) => `${fill} ${alpha}`))); });
  assert.ok(drawn.includes("#eb6834 1") && drawn.includes("#4a505c 0.35"), "the change is solid and the rest is seen through");
  assert.equal(page["map-source"].textContent, "a\\u202eb");
  assert.equal(page["map-list-name"].textContent, "Changed files");
  assert.equal(page["map-sum"].textContent, "2 files, +10 −0. 1 not in the city. Looking for what uses it…");
  assert.deepEqual([page["map-by-color"].hidden, page["map-by-change"].hidden], [true, false]);
  const [outside, inside] = page["map-files"].children.map((row) => row.firstChild);
  assert.match(outside.title, /not in the city/);
  assert.equal(inside.title, "src/low.py");
  outside["on click"]();
  inside["on click"]();
  assert.deepEqual(opened.splice(0), [["changes", data, 0], ["changes", data, 1]]);
  paint(() => inside["on focus"]());
  assert.ok(color.lines.includes("#ffffff"), "a row marks its block");
  paint(() => inside["on blur"]());
  assert.equal(color.lines.includes("#ffffff"), false);
  // From every side a click on the changed roof opens the diff, also through the tower.
  let through = 0;
  for (let turn = 0; turn < 12; turn += 1) {
    paint(() => canvas["on keydown"]({ key: "ArrowLeft", preventDefault() {} }));
    for (let step = 0; step < 3; step += 1) paint(() => canvas["on keydown"]({ key: "ArrowLeft", preventDefault() {} }));
    const [x, y] = spots.get("low.py");
    mouse("move", x, y + 20);
    assert.match(page["map-tip"].textContent, /low\.py.*\+9 −0\. Click for the diff/);
    assert.equal(canvas.style.cursor, "pointer");
    mouse("down", x, y + 20); mouse("up", x, y + 20);
    through += 1;
  }
  assert.equal(opened.splice(0).filter(([, , at]) => at === 1).length, through);
  // Every other block is still chosen for its numbers.
  let chosen = 0;
  for (let x = 0; x < 900; x += 15) for (let y = 0; y < 600; y += 15) { mouse("down", x, y); mouse("up", x, y); chosen += !page["map-card"].hidden && page["map-card-name"].textContent === "tower.py"; }
  assert.ok(chosen > 20 && opened.length > 5);
  opened.length = 0;

  // Local changes are read again when the tab opens; Refresh reads both; a late answer is dropped.
  let before = answers.length;
  map.show("/work/other");
  assert.deepEqual(answers.slice(before).map((a) => a.path), ["review?source=changes"]);
  page["map-reload"]["on click"]();
  assert.deepEqual(answers.slice(before + 1).map((a) => a.path), ["map", "review?source=changes"]);
  answers.at(-2).resolve({ ...found, folder: "src", files });
  answers.at(-1).resolve({ ...data, title: "new" });
  answers[before].resolve({ ...data, title: "late" });
  await settle();
  assert.equal(page["map-source"].textContent, "new");
  // What Review hands over is shown as it is; a pull request is not read again.
  before = answers.length;
  map.give("/work/other", "changes", { ...data, title: "given" });
  map.show("/work/other");
  map.give("/work/other", "pr:7", { ...data, title: "#7", files: [] });
  map.show("/work/other");
  map.show("/work/other");
  assert.equal(answers.length, before);
  assert.equal(page["map-files"].textContent, "Nothing changed here.");
  // The list read again keeps the focus and its place.
  map.give("/work/other", "changes", data);
  page["map-files"].children[1].firstChild.focus();
  page["map-files"].scrollTop = 30;
  map.give("/work/other", "changes", { ...data });
  assert.equal(document.activeElement, page["map-files"].children[1].firstChild);
  assert.equal(page["map-files"].scrollTop, 30);
  // Other changes start at the top of the list.
  map.give("/work/other", "pr:9", data);
  assert.equal(page["map-files"].scrollTop, 0);
  map.give("/work/other", "changes", data);
  // A choice that is still being read is what Refresh and coming back to the tab ask for, and
  // "No changes" takes it back.
  menu(2);
  map.show("/work/other");
  assert.equal(answers.at(-1).path, "review?source=branch");
  page["map-source"]["on click"]();
  assert.deepEqual(page.menu.children.filter((row) => row.attributes["aria-checked"] === "true").map((row) => row.textContent.startsWith("This branch")), [true], "the menu marks the choice");
  page.menu = undefined;
  page["map-reload"]["on click"]();
  assert.equal(answers.at(-1).path, "review?source=branch");
  answers.at(-2).resolve({ ...found, folder: "src", files });
  menu(0);
  answers.at(-1).resolve(data);
  await settle();
  assert.equal(page["map-source"].textContent, "Show changes");
  menu(2);
  const late = answers.at(-1);
  menu(0);
  late.reject(new Error("late"));
  await settle();
  assert.deepEqual(reported, []);
  menu(2);
  map.show("/work/another"); // an answer about the other project comes too late
  answers.at(-2).resolve(data);
  answers.at(-1).resolve({ ...found, folder: "src", files });
  await settle();
  assert.equal(page["map-source"].textContent, "Show changes");
  map.show("/work/other");
  answers.at(-1).resolve({ ...found, folder: "src", files });
  await settle();
  // Local changes that were handed over are read again the next time.
  before = answers.length;
  map.give("/work/other", "changes", data);
  map.show("/work/other");
  map.show("/work/other");
  assert.equal(answers.length, before + 1);
  // A pull request that is still being read is asked for again when the tab opens, also before the
  // project is known; one that was read is not.
  map.give("/work/other", "pr:6", data);
  map.show("/work/other");
  menu(3);
  answers.at(-1).resolve({ pulls: [{ number: 5, title: "T", author: "a", base: "main", draft: false }] });
  await settle();
  page.menu.children.find((row) => row["on click"])["on click"]();
  before = answers.length;
  map.show("");
  assert.deepEqual(answers.slice(before).map((a) => a.path), ["review?source=pr:5".replace(":", "%3A")]);
  answers.at(-1).resolve(data);
  await settle();
  map.show("/work/other");
  assert.equal(answers.length, before + 1);
  // The pull request menu does not open for someone who went on to something else.
  for (const away of [() => { page["map-source"].offsetParent = null; }, () => { document.activeElement = { id: "message" }; }, () => { page.menu = "other"; }, () => {}]) {
    page["map-source"].offsetParent = {};
    menu(3);
    document.activeElement = null;
    away();
    answers.at(-1).resolve({ pulls: [{ number: 7, title: "T", author: "a", base: "main", draft: false }] });
    await settle();
    assert.equal(Boolean(page.menu?.children), away.toString() === "() => {}");
    if (page.menu === "other") page.menu = undefined;
  }
  page.menu = undefined;
  page["map-source"].offsetParent = {};
  menu(3);
  answers.at(-1).resolve({ pulls: [] });
  await settle();
  assert.deepEqual(reported.splice(0), ["This repo has no open pull requests."]);
  // The names stand on the largest changes, and a file that is not drawn is outside the city.
  const many = Array.from({ length: MAX_BLOCKS + 1 }, (_, at) => [`f${at}.py`, at ? 9000 : 1, 1, 1, false]);
  map.give("/work/other", "pr:8", { ...data, files: Array.from({ length: 9 }, (_, at) => change(`f${at}.py`, 10 + at)) });
  page["map-reload"]["on click"]();
  answers.at(-2).resolve({ ...found, folder: "", files: many });
  await settle();
  assert.match(page["map-sum"].textContent, /1 not in the city/);
  assert.equal(page["map-files"].children[0].firstChild.className, "outside");
  spots.clear();
  canvas["on keydown"]({ key: "+", preventDefault() {} });
  assert.ok(spots.has("f8.py") && !spots.has("f1.py"));

  // An error is told, and the colors come back. So they do for "No changes" and another project.
  page["map-reload"]["on click"]();
  answers.at(-2).resolve({ ...found, folder: "src", files });
  answers.at(-1).reject(new Error("GitHub is away"));
  await settle();
  assert.deepEqual(reported, ["GitHub is away"]);
  assert.equal(page["map-source"].textContent, "Show changes");
  assert.equal(page["map-list-name"].textContent, "Look at first");
  map.give("/work/other", "pr:7", data);
  menu(0);
  assert.equal(page["map-source"].textContent, "Show changes");
  map.give("/work/other", "pr:7", data);
  map.show("/work/third");
  assert.equal(page["map-source"].textContent, "Show changes");
  map.give("/work/fourth", "pr:7", data);
  map.show("/work/fourth");
  assert.equal(page["map-source"].textContent, "a\\u202eb");
}

// An @name in a message attaches a file, so none may come out of a file's name.
for (const path of ["src/b @.env .py", "@.env", "a\t@x\n@y", "a(@/etc/hosts", "\u00e9@.env", "\u200b@.env"]) {
  assert.doesNotMatch(question(path), /(?<![A-Za-z0-9_/\\])@|[\t\n]/, path);
}
assert.match(question("lib/@scope/x.py"), /^Read lib\/@scope\/x\.py and/);

console.log("map checks passed");
