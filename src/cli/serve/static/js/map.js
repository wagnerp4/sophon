// The Map view: the project's code as a city that can be turned. The files to look at first stand
// beside it. File names can come from strangers, so they go in as text, hidden characters visible.

import { ABOVE, COLORS, MAX_BLOCKS, colorOf, covers, faces, farthestFirst, firstLook, hottest, lens, plan, shade, turned, zoomed } from "./city.js";
import { el, showHidden } from "./render.js";

const LISTED = 40;
const GROUND = ["#141922", "#1b212c", "#222a37"];
const PICKED = "#f3c969";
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

// The question for the message box. An @name in a message attaches that file, and a file from a
// stranger's repo can be called "x @.env .py", so such an @ is written out like hidden characters.
export function question(path) {
  const name = showHidden(path).replace(/[\t\n]/g, " ").replace(/(?<![\w/\\])@/g, "\\u0040");
  return `Read ${name} and explain what it does and what makes it risky to change.`;
}

// get(path) asks the engine about the open chat, ask(text) puts a question in the message box.
export function createMap({ get, ask }) {
  const $ = (id) => document.getElementById(id);
  let project = null;
  let files = null;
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
      city = files.length ? plan(files, found.name) : null;
      picked = files.find((file) => file.path === picked?.path) || null;
      pointed = null;
      say(files.length ? "" : "There are no code files here.");
      $("map-sum").textContent = files.length ? mapSummary(files, found.cut) : "";
      $("map-since").textContent = `Height: commits since ${showHidden(found.since)}`;
      list();
      pick(picked);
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
    $("map-above").disabled = $("map-in").disabled = $("map-out").disabled = Boolean(text);
  }

  function list() {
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
    $("map-files").replaceChildren(...rows);
  }

  function pick(file) {
    picked = file;
    for (const row of $("map-files").children) row.firstChild.setAttribute("aria-pressed", String(row.file === file));
    $("map-card").hidden = !file;
    if (file) {
      $("map-card-name").textContent = showHidden(file.path);
      $("map-card-facts").textContent = facts(file);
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
      const color = block.file === picked ? PICKED : colorOf(block.file.complexity);
      const sides = faces(block, look, at);
      for (const [points, light] of sides) fill(pen, points, light < 1 ? shade(color, light) : color, block.file === pointed ? "#ffffff" : shade(color, light * 0.85));
      shapes.push([block, sides]);
    });
    labels(pen, at);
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
    const named = [picked, ...hottest(files).slice(0, 3).filter((file) => file.commits)].filter((file) => blocks.has(file));
    const names = named.map((file) => [file.path.split("/").pop(), over(blocks.get(file)), PICKED]);
    const top = city.grounds.filter((ground) => ground.depth === 1).sort((a, b) => b.w * b.h - a.w * a.h).slice(0, 14);
    names.push(...top.map((ground) => [`${ground.name}/`, at(ground.x + ground.w / 2, ground.y + ground.h / 2), "#e8ebf1"]));
    pen.font = `600 12px ${getComputedStyle(document.body).fontFamily}`;
    pen.textAlign = "center";
    pen.textBaseline = "middle";
    const used = [];
    for (const [name, [x, y], color] of names) {
      const shown = showHidden(name);
      const text = shown.length > 28 ? `${shown.slice(0, 27)}…` : shown;
      const half = pen.measureText(text).width / 2 + 6;
      if (used.some(([ox, oy, other]) => Math.abs(x - ox) < half + other && Math.abs(y - oy) < 20)) continue;
      used.push([x, y, half]);
      pen.fillStyle = "#0b0d11d0";
      pen.fillRect(x - half, y - 10, 2 * half, 20);
      pen.fillStyle = color;
      pen.fillText(text, x, y);
    }
  }

  function under(event) {
    for (let at = shapes.length - 1; at >= 0; at -= 1) {
      const [block, sides] = shapes[at];
      if (sides.some(([points]) => covers(points, event.offsetX, event.offsetY))) return block.file;
    }
    return null;
  }

  function point(event) {
    const file = event && city ? under(event) : null;
    const tip = $("map-tip");
    tip.hidden = !file;
    if (file) {
      tip.replaceChildren(el("strong", "", showHidden(file.path)), el("span", "", facts(file)));
      const canvas = $("map-canvas");
      tip.style.left = `${Math.max(8, Math.min(event.offsetX + 14, canvas.clientWidth - tip.offsetWidth - 8))}px`;
      tip.style.top = `${Math.max(8, Math.min(event.offsetY + 16, canvas.clientHeight - tip.offsetHeight - 8))}px`;
    }
    if (file === pointed) return;
    pointed = file;
    draw();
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
      if (click && city) pick(under(event));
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

  return {
    start() {
      listen($("map-canvas"));
      $("map-above").addEventListener("click", () => change(look.pitch === ABOVE ? firstLook() : { ...firstLook(), yaw: 0, pitch: ABOVE }));
      $("map-in").addEventListener("click", () => change(zoomed(look, 1.4)));
      $("map-out").addEventListener("click", () => change(zoomed(look, 1 / 1.4)));
      $("map-reload").addEventListener("click", () => load());
      $("map-ask").addEventListener("click", () => {
        if (picked) ask(question(picked.path));
      });
      $("map-ramp").replaceChildren(...COLORS.map((color) => {
        const step = el("span");
        step.style.background = color;
        return step;
      }));
      new ResizeObserver(draw).observe($("map-canvas"));
    },
    // Reads the code once for a project; Refresh reads it again.
    show(root) {
      if (root && project && root !== project) {
        forget();
        look = firstLook();
        loading = false; // the reading below makes an answer about the other project too late
      }
      if (root) project = root;
      if (!files) load();
      else draw();
    },
  };
}
