// The Map view: the project's code as a city that can be turned. The files to look at first stand
// beside it. File names can come from strangers, so they go in as text, hidden characters visible.

import { ABOVE, COLORS, MAX_BLOCKS, colorOf, covers, faces, farthestFirst, firstLook, hottest, lens, plan, shade, turned, zoomed } from "./city.js";
import { caveats, changesSummary, drawArcs, litBy, plainPath, reasons, sorted, useQuestion, usesSummary } from "./impact.js";
import { el, showHidden } from "./render.js";
import { counts, sourceMenu } from "./review.js";

const LISTED = 40;
const GROUND = ["#141922", "#1b212c", "#222a37"];
const PICKED = "#f3c969";
const CHANGED = "#eb6834";
const USES = "#f3c969"; // uses what changed
const FAR = "#8a7440"; // uses those
const CHOSEN = "#e8ebf1"; // the picked file while changes are lit, when the other colors are taken
const MAX_ARCS = 120;
const REST = "#4a505c"; // files that did not change; seen through, so that no tower hides a change
const NAMED = 6; // changed files with a name in the city
const CLICK_PIXELS = 5; // a hand moves a little during a click

const count = (value, word) => `${value.toLocaleString("en")} ${word}${value === 1 ? "" : "s"}`;

export function fileFrom([path, lines, commits, complexity, estimated]) {
  return { path, lines, commits, complexity, estimated };
}

export function facts(file) {
  return `${count(file.lines, "line")}, ${count(file.commits, "commit")}, complexity ${file.estimated ? "~" : ""}${file.complexity.toLocaleString("en")}`;
}

export function mapSummary(files, cut) {
  const lines = files.reduce((sum, file) => sum + file.lines, 0);
  const drawn = files.length > MAX_BLOCKS ? ` The ${MAX_BLOCKS.toLocaleString("en")} largest are drawn.` : "";
  return `${count(files.length, "file")}, ${count(lines, "line")}.${drawn}${cut ? " Not everything was read." : ""}`;
}

// The question for the message box.
export function question(path) {
  return `Read ${plainPath(path)} and explain what it does and what makes it risky to change.`;
}

// get(path) asks the engine about the open chat, ask(text) puts a question in the message box,
// open(source, data, at) shows the diff of a changed file, report(error) shows an error.
export function createMap({ get, ask, open, report }) {
  const $ = (id) => document.getElementById(id);
  let project = null;
  let files = null;
  let folder = "";
  let cut = false;
  let source = ""; // whose changes light up, "" for none
  let wanted = ""; // the source chosen last; its changes may still be on their way
  let changed = null; // what the engine said about them
  let listed = null; // whose files the list shows
  let lit = new Map();
  let impact = null; // what the engine found to use the changed code, or { error }
  let used = new Map(); // file -> how it uses changed code
  let far = new Set(); // files that use those
  let seeking = 0; // which search for uses is the latest
  let asking = 0; // which reading of the changes is the latest
  let given = false; // the Review view handed over what it shows
  let city = null;
  let look = firstLook();
  let picked = null;
  let pointed = null;
  let shapes = []; // what was drawn, for finding the block under the pointer
  let drag = null;
  let reading = 0; // which reading is the latest
  let loading = false;
  let queued = false;

  async function load() {
    if (loading) return;
    const turn = (reading += 1);
    loading = true;
    $("map-reload").textContent = "Reading…"; // not disabled, because that would take the focus away
    if (!files) say("Reading the code…");
    try {
      const found = await get("map");
      if (turn !== reading) return;
      files = found.files.map(fileFrom);
      [folder, cut] = [found.folder, found.cut];
      city = files.length ? plan(files, found.name) : null;
      if (!picked?.outside) picked = files.find((file) => file.path === picked?.path) || null;
      pointed = null;
      say(files.length ? "" : "There are no code files here.");
      $("map-since").textContent = `Height: commits since ${showHidden(found.since)}`;
      relight();
    } catch (error) {
      if (turn !== reading) return;
      forget();
      say(error.message || "The code could not be read.");
    } finally {
      if (turn === reading) {
        loading = false;
        $("map-reload").textContent = "Refresh";
      }
    }
  }

  async function readChanges(next) {
    const turn = (asking += 1);
    wanted = next;
    if (!next) return light("", null);
    $("map-source").textContent = "Reading the changes…";
    try {
      const data = await get(`review?source=${encodeURIComponent(next)}`);
      if (turn === asking) light(next, data);
    } catch (error) {
      if (turn !== asking) return;
      light("", null);
      report(error);
    }
  }

  function light(next, data) {
    // The last answer stays until the new one only when it is about the very same changes.
    if (next !== source || JSON.stringify(data) !== JSON.stringify(changed)) impact = null;
    [source, wanted, changed] = [next, next, data];
    $("map-source").textContent = data ? showHidden(data.title) : "Show changes";
    $("map-by-color").hidden = Boolean(data);
    $("map-by-change").hidden = !data;
    seekUses();
    if (files) relight();
  }

  async function seekUses() {
    const turn = (seeking += 1);
    if (!changed?.files.length) return;
    let found;
    try {
      found = await get(`impact?source=${encodeURIComponent(source)}`);
    } catch (error) {
      found = { error: error.message || "What uses the change could not be read." };
    }
    if (turn !== seeking) return;
    impact = found;
    if (files) relight();
  }

  const changedPaths = () => new Set(changed.files.flatMap((file) => [file.path, file.old_path]));

  function relight() {
    const drawn = city ? city.blocks.map((block) => block.file) : [];
    lit = changed ? litBy(changed.files, drawn, folder) : new Map();
    const place = new Map(drawn.map((file) => [(folder ? `${folder}/` : "") + file.path, file]));
    const uses = impact && !impact.error ? impact : { uses: [], far: [] };
    used = new Map(uses.uses.map((use) => [place.get(use.path), use]).filter(([file]) => file && !lit.has(file)));
    far = new Set(uses.far.map((path) => place.get(path)).filter(Boolean));
    $("map-sum").textContent = !files.length ? "" : changed ? `${changesSummary(changed, lit)}${changed.files.length ? ` ${usesSummary(impact, changedPaths())}` : ""}` : mapSummary(files, cut);
    list();
    if (picked?.outside) picked = place.get(picked.path) || (useOf(picked) ? picked : null);
    pick(picked);
  }

  // How a file uses changed code. One outside the city is known by its path in the checkout only.
  function useOf(file) {
    return file?.outside ? impact?.uses?.find((use) => use.path === file.path) : used.get(file);
  }

  function forget() {
    files = city = picked = pointed = null;
    $("map-sum").textContent = "";
    $("map-files").replaceChildren();
    $("map-card").hidden = $("map-tip").hidden = true;
  }

  function say(text) {
    $("map-note").textContent = text;
    $("map-note").hidden = !text;
    $("map-body").hidden = Boolean(text);
    $("map-above").disabled = $("map-in").disabled = $("map-out").disabled = $("map-source").disabled = Boolean(text);
  }

  function list() {
    $("map-list-name").textContent = changed ? "Changed files" : "Look at first";
    if (changed) return listChanges();
    const rows = hottest(files).slice(0, LISTED).map((file) => {
      const row = document.createElement("li");
      const open = el("button");
      open.type = "button";
      open.title = `${showHidden(file.path)}: ${facts(file)}`;
      open.append(el("span", "name", `\u200e${showHidden(file.path)}\u200e`));
      open.addEventListener("click", () => pick(file));
      row.file = file;
      row.appendChild(open);
      return row;
    });
    fillList(rows);
  }

  // The same list read again keeps its place and the focus.
  function fillList(rows) {
    const box = $("map-files");
    const [top, title] = [listed === source ? box.scrollTop : 0, box.contains(document.activeElement) ? document.activeElement.title : null];
    box.replaceChildren(...rows);
    box.scrollTop = top;
    listed = source;
    if (title !== null) rows.find((row) => row.firstChild?.title === title)?.firstChild.focus({ preventScroll: true });
  }

  function listChanges() {
    const place = new Map([...lit].map(([file, at]) => [at, file]));
    const rows = changed.files.map((change, at) => fileRow(change.path, place.get(at), counts(change), "", () => open(source, changed, at)));
    fillList(rows.length ? [...rows, ...listUses()] : [el("li", "muted", "Nothing changed here.")]);
  }

  function fileRow(path, file, more, why, go) {
    const row = document.createElement("li");
    const show = el("button", file ? "" : "outside");
    show.type = "button";
    show.title = `${showHidden(path)}${file ? "" : " (not in the city)"}${why ? `: ${why}` : ""}`;
    show.append(el("span", "name", `\u200e${showHidden(path)}\u200e`), ...more);
    if (why) show.append(el("span", "why", why));
    show.addEventListener("click", go);
    for (const type of ["pointerenter", "focus"]) show.addEventListener(type, () => mark(file || null));
    for (const type of ["pointerleave", "blur"]) show.addEventListener(type, () => mark(null));
    row.appendChild(show);
    return row;
  }

  function listUses() {
    if (!impact) return [el("li", "muted", "Looking for what uses it…")];
    const notes = caveats(impact).map((text) => el("li", "muted", text));
    if (impact.error) return notes;
    const { code, tests, inside } = sorted(impact, changedPaths());
    const block = new Map([...used].map(([file, use]) => [use, file]));
    const diffOf = (path) => changed.files.findIndex((file) => file.path === path || file.old_path === path);
    const part = (title, rows) => (rows.length ? [el("li", "heading", `${title} (${rows.length.toLocaleString("en")})`), ...rows] : []);
    const using = (use) => fileRow(use.path, block.get(use), [], reasons(use).join("; "), () => pick(block.get(use) || { path: use.path, outside: true }));
    const toDiff = (path, why) => {
      const at = diffOf(path);
      return fileRow(path, [...lit].find(([, place]) => place === at)?.[0], [], why, () => open(source, changed, at));
    };
    return [
      ...part("Uses what changed", code.map(using)),
      ...part("Tests that use it", tests.map(using)),
      ...part("Unchanged code in changed files", inside.map((use) => toDiff(use.path, reasons(use).join("; ")))),
      ...part("Changed, and no test found", impact.untested.filter(([path]) => diffOf(path) >= 0).map(([path, name]) => toDiff(path, showHidden(name)))),
      ...notes,
    ];
  }

  function mark(file) {
    if (file === pointed) return;
    pointed = file;
    draw();
  }

  function pick(file) {
    picked = file;
    for (const row of changed ? [] : $("map-files").children) row.firstChild.setAttribute("aria-pressed", String(row.file === file));
    $("map-card").hidden = !file;
    if (file) {
      $("map-card-name").textContent = showHidden(file.path);
      const use = useOf(file);
      $("map-card-facts").replaceChildren(...[file.outside ? "Not in the city" : facts(file), ...(use ? reasons(use) : [])].map((text) => el("span", "", text)));
      $("map-ask").textContent = use ? "Ask if the change breaks it" : "Ask about this file";
    }
    draw();
  }

  function draw() {
    if (queued) return;
    queued = true;
    requestAnimationFrame(() => {
      queued = false;
      if (city && $("map-canvas").clientWidth) paint();
    });
  }

  function paint() {
    const canvas = $("map-canvas");
    const [width, height, ratio] = [canvas.clientWidth, canvas.clientHeight, devicePixelRatio || 1];
    const [wide, high] = [Math.round(width * ratio), Math.round(height * ratio)];
    if (canvas.width !== wide || canvas.height !== high) Object.assign(canvas, { width: wide, height: high });
    const pen = canvas.getContext("2d");
    pen.setTransform(ratio, 0, 0, ratio, 0, 0);
    pen.clearRect(0, 0, width, height);
    pen.lineJoin = "round";
    pen.lineWidth = 0.6;
    const at = lens(look, width, height);
    shapes = [];
    farthestFirst(city.root, look.yaw, (ground, block) => {
      if (ground) {
        const { x, y, w, h } = ground;
        return fill(pen, [at(x, y), at(x + w, y), at(x + w, y + h), at(x, y + h)], GROUND[Math.min(ground.depth, 2)], "#2b3443");
      }
      const color = colorFor(block.file);
      pen.globalAlpha = color === REST ? 0.35 : 1;
      const sides = faces(block, look, at);
      for (const [points, light] of sides) fill(pen, points, light < 1 ? shade(color, light) : color, block.file === pointed || (block.file === picked && changed) ? "#ffffff" : shade(color, light * 0.85));
      shapes.push([block, sides]);
      pen.globalAlpha = 1;
    });
    if (used.size) arcs(pen, at);
    labels(pen, at);
  }

  function colorFor(file) {
    if (!changed) return file === picked ? PICKED : colorOf(file.complexity);
    if (lit.has(file)) return CHANGED;
    if (used.has(file)) return USES;
    return file === picked ? CHOSEN : far.has(file) ? FAR : REST;
  }

  // Lines from the files that use changed code to it. One that is chosen or pointed at stands out.
  function arcs(pen, at) {
    const top = new Map(city.blocks.map((block) => [block.file, at(block.x + block.w / 2, block.y + block.h / 2, block.tall)]));
    const place = new Map([...lit].map(([file, index]) => [changed.files[index].path, file]));
    for (const [file, index] of lit) if (changed.files[index].old_path) place.set(changed.files[index].old_path, file);
    const lines = [...used].flatMap(([file, use]) => [...new Set(use.calls.map((call) => place.get(call[2])))].filter(Boolean).map((to) => [file, to]));
    const own = lines.filter(([file, to]) => [file, to].includes(pointed) || file === picked);
    const shown = own.length ? own : lines.slice(0, MAX_ARCS);
    drawArcs(pen, USES, own.length > 0, shown.map(([from, to]) => [top.get(from), top.get(to)]));
  }

  function fill(pen, points, color, line) {
    pen.beginPath();
    for (const point of points) pen.lineTo(...point);
    pen.closePath();
    pen.fillStyle = color;
    pen.fill();
    pen.strokeStyle = line;
    pen.stroke();
  }

  function labels(pen, at) {
    const over = (block) => at(block.x + block.w / 2, block.y + block.h / 2, block.tall);
    const blocks = new Map(city.blocks.map((block) => [block.file, block]));
    const size = ([, at]) => changed.files[at].added + changed.files[at].removed;
    const first = changed
      ? [...lit].filter(([file]) => blocks.has(file)).sort((a, b) => size(b) - size(a)).slice(0, NAMED).map(([file]) => file)
      : hottest(files).slice(0, 3).filter((file) => file.commits);
    const named = [pointed && (lit.has(pointed) || used.has(pointed)) ? pointed : null, picked, ...first, ...[...used].filter(([, use]) => !use.test).slice(0, NAMED).map(([file]) => file)].filter((file) => blocks.has(file));
    const names = [...new Set(named)].map((file) => {
      const [x, y] = over(blocks.get(file));
      // A changed block can be small, so its name stands above it and not on it.
      return [file.path.split("/").pop(), [x, changed ? y - 20 : y], lit.has(file) ? "#ffb38f" : used.has(file) || !changed ? PICKED : CHOSEN];
    });
    const top = city.grounds.filter((ground) => ground.depth === 1).sort((a, b) => b.w * b.h - a.w * a.h).slice(0, 14);
    names.push(...top.map((ground) => [`${ground.name}/`, at(ground.x + ground.w / 2, ground.y + ground.h / 2), "#e8ebf1"]));
    pen.font = `600 12px ${getComputedStyle(document.body).fontFamily}`;
    pen.textAlign = "center";
    pen.textBaseline = "middle";
    const taken = [];
    for (const [name, [x, y], color] of names) {
      const shown = showHidden(name);
      const text = shown.length > 28 ? `${shown.slice(0, 27)}…` : shown;
      const half = pen.measureText(text).width / 2 + 6;
      if (taken.some(([ox, oy, other]) => Math.abs(x - ox) < half + other && Math.abs(y - oy) < 20)) continue;
      taken.push([x, y, half]);
      pen.fillStyle = "#0b0d11d0";
      pen.fillRect(x - half, y - 10, 2 * half, 20);
      pen.fillStyle = color;
      pen.fillText(text, x, y);
    }
  }

  function under(event) {
    let front = null;
    for (let at = shapes.length - 1; at >= 0; at -= 1) {
      const [{ file }, sides] = shapes[at];
      const bright = lit.has(file) || used.has(file);
      if ((front && !bright) || !sides.some(([points]) => covers(points, event.offsetX, event.offsetY))) continue;
      if ((!lit.size && !used.size) || bright) return file;
      front = file; // what is lit shows through it, so look for one behind it
    }
    return front;
  }

  function point(event) {
    const file = event && city ? under(event) : null;
    const tip = $("map-tip");
    tip.hidden = !file;
    $("map-canvas").style.cursor = lit.has(file) ? "pointer" : "";
    if (file) {
      const change = changed?.files[lit.get(file)];
      const lines = change ? [`+${change.added} −${change.removed}. Click for the diff.`] : used.has(file) ? reasons(used.get(file)) : far.has(file) ? ["Uses a file that uses what changed."] : [];
      const more = lines.map((text) => el("span", "", text));
      tip.replaceChildren(el("strong", "", showHidden(file.path)), el("span", "", facts(file)), ...more);
      const canvas = $("map-canvas");
      tip.style.left = `${Math.max(8, Math.min(event.offsetX + 14, canvas.clientWidth - tip.offsetWidth - 8))}px`;
      tip.style.top = `${Math.max(8, Math.min(event.offsetY + 16, canvas.clientHeight - tip.offsetHeight - 8))}px`;
    }
    mark(file);
  }

  function change(next) {
    look = next;
    $("map-above").setAttribute("aria-pressed", String(look.pitch === ABOVE));
    point(null);
    draw();
  }

  function key(event) {
    const step = { ArrowLeft: [0.15, 0], ArrowRight: [-0.15, 0], ArrowUp: [0, 0.1], ArrowDown: [0, -0.1] }[event.key];
    if (event.ctrlKey || event.metaKey || event.altKey) return;
    if (step) change(turned(look, ...step));
    else if (event.key === "+" || event.key === "=") change(zoomed(look, 1.25));
    else if (event.key === "-") change(zoomed(look, 0.8));
    else return;
    event.preventDefault();
  }

  function listen(canvas) {
    canvas.addEventListener("pointerdown", (event) => {
      if (event.button !== 0) return;
      drag = { x: event.clientX, y: event.clientY, moved: 0 };
      canvas.setPointerCapture(event.pointerId);
    });
    canvas.addEventListener("pointermove", (event) => {
      if (!drag) return point(event);
      const [dx, dy] = [event.clientX - drag.x, event.clientY - drag.y];
      drag = { x: event.clientX, y: event.clientY, moved: drag.moved + Math.abs(dx) + Math.abs(dy) };
      if (drag.moved < CLICK_PIXELS) return;
      if (event.shiftKey) change({ ...look, x: look.x + dx, y: look.y + dy });
      else change(turned(look, -dx * 0.008, dy * 0.006));
    });
    canvas.addEventListener("pointerup", (event) => {
      const click = drag && drag.moved < CLICK_PIXELS;
      drag = null;
      const file = click && city ? under(event) : null;
      if (lit.has(file)) open(source, changed, lit.get(file));
      else if (click && city) pick(file);
    });
    canvas.addEventListener("pointercancel", () => {
      drag = null;
    });
    canvas.addEventListener("pointerleave", () => point(null));
    canvas.addEventListener("wheel", (event) => {
      event.preventDefault();
      const pixels = event.deltaY * (event.deltaMode ? 16 : 1);
      const [x, y] = [event.offsetX - canvas.clientWidth / 2, event.offsetY - canvas.clientHeight / 2];
      change(zoomed(look, Math.exp(-Math.max(-100, Math.min(100, pixels)) * 0.004), x, y));
    }, { passive: false });
    canvas.addEventListener("keydown", key);
  }

  // Another project: nothing of the last one stays.
  function enter(root) {
    if (root && project && root !== project) {
      asking += 1;
      light("", null);
      forget();
      look = firstLook();
      loading = false; // the next reading makes an answer about the other project too late
    }
    if (root) project = root;
  }

  return {
    start() {
      listen($("map-canvas"));
      $("map-source").addEventListener("click", () => {
        const none = { value: "", label: "No changes", detail: "Color shows the complexity.", current: !wanted };
        sourceMenu({ button: $("map-source"), title: "Which changes light up", current: wanted, first: [none], get, choose: readChanges, report });
      });
      $("map-above").addEventListener("click", () => change(look.pitch === ABOVE ? firstLook() : { ...firstLook(), yaw: 0, pitch: ABOVE }));
      $("map-in").addEventListener("click", () => change(zoomed(look, 1.4)));
      $("map-out").addEventListener("click", () => change(zoomed(look, 1 / 1.4)));
      $("map-reload").addEventListener("click", () => {
        load();
        if (wanted) readChanges(wanted);
      });
      $("map-ask").addEventListener("click", () => {
        const use = useOf(picked);
        if (picked) ask(use ? useQuestion(use, source) : question(picked.path));
      });
      $("map-ramp").replaceChildren(...COLORS.map((color) => {
        const step = el("span");
        step.style.background = color;
        return step;
      }));
      new ResizeObserver(draw).observe($("map-canvas"));
    },
    // Lights up changes that were read already, for the next time the view opens.
    give(root, next, data) {
      enter(root);
      asking += 1;
      given = true;
      light(next, data);
    },
    // Reads the code once for a project; Refresh reads it again. Local changes are read each time.
    show(root) {
      enter(root);
      if (wanted && !given && !(wanted === source && source.startsWith("pr:"))) readChanges(wanted);
      given = false;
      if (!files) load();
      else draw();
    },
  };
}
