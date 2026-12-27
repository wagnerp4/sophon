// Checks the Map view: the plan of the city, what covers what, and turning and zooming.
// With a file name it prints the blocks for those files instead, to compare with cli/code_city.py.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { ABOVE, COLORS, MAX_BLOCKS, colorOf, covers, faces, farthestFirst, firstLook, hottest, lens, plan, turned, zoomed } from "../../src/cli/serve/static/js/city.js";
import { createMap, facts, fileFrom, mapSummary } from "../../src/cli/serve/static/js/map.js";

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
assert.deepEqual([1, 3, 49, 50, 900].map(colorOf), [COLORS[0], COLORS[1], COLORS[5], COLORS[6], COLORS[6]]);
assert.deepEqual(hottest([file("b", 1, 1, 4), file("a", 1, 1, 4), file("c", 1, 5, 1)]).map((f) => f.path), ["c", "a", "b"]);

// From every side: a block is drawn after the blocks behind it, and its roof is found by a click.
const many = Array.from({ length: 40 }, (_, at) => file(`d${at % 5}/f${at}.py`, 30 + ((at * 37) % 400), at % 7));
const city = plan(many, "r");
for (let turn = 0; turn < 24; turn += 1) {
  const look = turned(firstLook(), turn * 0.27 - 3, 0);
  const at = lens(look, 900, 600);
  const drawn = [];
  farthestFirst(city.root, look.yaw, (_ground, block) => block && drawn.push(block));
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
  assert.equal(zoomed(look, 1e9).zoom, 12);
  assert.equal(zoomed(look, 0).zoom, 0.6);
  const above = turned(look, 0, 99);
  assert.equal(above.pitch, ABOVE);
  assert.equal(faces(city.blocks[0], above, lens(above, 900, 600)).length, 1);
}

assert.equal(facts(file("a", 1, 1200, 7, true)), "1 line, 1,200 commits, complexity ~7");
assert.equal(mapSummary([file("a", 1)], true), "1 file, 1 line. Not everything was read.");

// The view: one reading at a time, errors in words, hidden characters shown, one reading per project.
{
  const page = {};
  const heard = {};
  const node = () => ({
    children: [], hidden: false, disabled: false, style: {}, attributes: {}, text: "",
    append(...items) { this.children.push(...items); },
    appendChild(item) { this.children.push(item); return item; },
    replaceChildren(...items) { this.children = items; },
    get firstChild() { return this.children[0]; },
    set textContent(value) { this.children = []; this.text = value; },
    get textContent() { return this.text + this.children.map((item) => item.textContent).join(""); },
    setAttribute(name, value) { this.attributes[name] = value; },
    addEventListener(type, run) { this[`on ${type}`] = run; },
    clientWidth: 0, clientHeight: 0,
  });
  globalThis.document = { createElement: node, getElementById: (id) => (page[id] ||= node()) };
  globalThis.requestAnimationFrame = (run) => run();
  globalThis.ResizeObserver = class { observe() {} };
  const answers = [];
  const map = createMap({ get: (path) => new Promise((resolve, reject) => answers.push({ path, resolve, reject })), ask: (text) => { heard.ask = text; } });
  const settle = () => new Promise((resolve) => setTimeout(resolve));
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
  page["map-reload"]["on click"]();
  answers[2].resolve({ ...found, files: [] });
  await settle();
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
  answers[5].resolve({ ...found, files: [["other.py", 1, 1, 1, false]] });
  await settle();
  assert.match(page["map-files"].textContent, /other\.py/);
}

console.log("map checks passed");
