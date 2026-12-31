// Draws a city on the map's canvas and lets the user turn it. What the blocks mean, their colors and
// what a click does come from the scene that shows: the project's files, or the functions of one.

import { ABOVE, covers, faces, farthestFirst, firstLook, lens, shade, turned, zoomed } from "./city.js";
import { el, showHidden } from "./render.js";

export const PICKED = "#f3c969";
export const CHANGED = "#eb6834";
export const USES = "#f3c969"; // uses what changed
export const CHOSEN = "#e8ebf1"; // the picked block while changes are lit, when the other colors are taken
export const REST = "#4a505c"; // what is not lit; seen through, so that no tower hides a change
const GROUND = ["#141922", "#1b212c", "#222a37"];
const CLICK_PIXELS = 5; // a hand moves a little during a click

const LEGENDS = ["map-by-color", "map-by-change", "map-by-part", "map-by-folder", "map-by-work", "map-by-step", "map-by-work-now"];

// Shows what the colors mean, for one of the views. Each calls it when it shows, so the button that
// only Sophon at work has goes here too.
export function legend(id) {
  for (const other of LEGENDS) document.getElementById(other).hidden = other !== id;
  document.getElementById("map-look").hidden = id !== "map-by-work-now";
}

// Shows or hides the buttons that lead from the city to another view.
export function choices(on) {
  for (const id of ["map-folders", "map-improve", "map-work", "map-steps"]) document.getElementById(id).hidden = !on;
}

// scene() gives what shows now, or null: { city, look, district (stands after a district's name), color(file), outlined(file), lit(file),
// anyLit(), lines(pen, over, pointed), names(pointed), about(file), opens(file), pick(file) }. over(file) is the place
// above a block. lit blocks are found through those that stand in front. The stage keeps `look` up to
// date, so each scene has its own.
export function createStage({ scene }) {
  const $ = (id) => document.getElementById(id);
  let pointed = null;
  let shapes = []; // what was drawn, for finding the block under the pointer
  let drag = null;
  let queued = false;

  function draw() {
    if (queued) return;
    queued = true;
    requestAnimationFrame(() => {
      queued = false;
      const [now, canvas] = [scene(), $("map-canvas")];
      if (!canvas.clientWidth) return;
      if (now) return paint(now);
      canvas.width = canvas.clientWidth; // wipes what was drawn of another project
      shapes = [];
    });
  }

  function paint(now) {
    const canvas = $("map-canvas");
    const [width, height, ratio] = [canvas.clientWidth, canvas.clientHeight, devicePixelRatio || 1];
    const [wide, high] = [Math.round(width * ratio), Math.round(height * ratio)];
    if (canvas.width !== wide || canvas.height !== high) Object.assign(canvas, { width: wide, height: high });
    const pen = canvas.getContext("2d");
    pen.setTransform(ratio, 0, 0, ratio, 0, 0);
    pen.clearRect(0, 0, width, height);
    pen.lineJoin = "round";
    pen.lineWidth = 0.6;
    const at = lens(now.look, width, height);
    shapes = [];
    farthestFirst(now.city.root, now.look.yaw, (ground, block) => {
      if (ground) {
        const { x, y, w, h } = ground;
        return fill(pen, [at(x, y), at(x + w, y), at(x + w, y + h), at(x, y + h)], GROUND[Math.min(ground.depth, 2)], "#2b3443");
      }
      const color = now.color(block.file);
      pen.globalAlpha = color === REST ? 0.35 : 1;
      const sides = faces(block, now.look, at);
      const bright = block.file === pointed || now.outlined(block.file);
      for (const [points, light] of sides) fill(pen, points, light < 1 ? shade(color, light) : color, bright ? "#ffffff" : shade(color, light * 0.85));
      shapes.push([block, sides]);
      pen.globalAlpha = 1;
    });
    const tops = new Map(now.city.blocks.map((block) => [block.file, at(block.x + block.w / 2, block.y + block.h / 2, block.tall)]));
    now.lines(pen, (file) => tops.get(file), pointed);
    labels(pen, now, at, tops);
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

  function labels(pen, now, at, tops) {
    const names = now.names(pointed).filter(([file]) => tops.has(file)).map(([file, name, color, above]) => {
      const [x, y] = tops.get(file);
      return [name, [x, y - above], color];
    });
    const top = now.city.grounds.filter((ground) => ground.depth === 1).sort((a, b) => b.w * b.h - a.w * a.h).slice(0, 14);
    names.push(...top.map((ground) => [`${ground.name}${now.district}`, at(ground.x + ground.w / 2, ground.y + ground.h / 2), "#e8ebf1"]));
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

  function under(event, now) {
    let front = null;
    for (let at = shapes.length - 1; at >= 0; at -= 1) {
      const [{ file }, sides] = shapes[at];
      const bright = now.lit(file);
      if ((front && !bright) || !sides.some(([points]) => covers(points, event.offsetX, event.offsetY))) continue;
      if (!now.anyLit() || bright) return file;
      front = file; // what is lit shows through it, so look for one behind it
    }
    return front;
  }

  function point(event) {
    const now = scene();
    const file = event && now ? under(event, now) : null;
    const tip = $("map-tip");
    tip.hidden = !file;
    $("map-canvas").style.cursor = file && now.opens(file) ? "pointer" : "";
    if (file) {
      const [name, ...lines] = now.about(file);
      tip.replaceChildren(el("strong", "", name), ...lines.map((text) => el("span", "", text)));
      const canvas = $("map-canvas");
      tip.style.left = `${Math.max(8, Math.min(event.offsetX + 14, canvas.clientWidth - tip.offsetWidth - 8))}px`;
      tip.style.top = `${Math.max(8, Math.min(event.offsetY + 16, canvas.clientHeight - tip.offsetHeight - 8))}px`;
    }
    mark(file);
  }

  function mark(file) {
    if (file === pointed) return;
    pointed = file;
    draw();
  }

  function change(next) {
    const now = scene();
    if (!now) return;
    now.look = next(now.look);
    $("map-above").setAttribute("aria-pressed", String(now.look.pitch === ABOVE));
    point(null);
    draw();
  }

  function key(event) {
    const step = { ArrowLeft: [0.15, 0], ArrowRight: [-0.15, 0], ArrowUp: [0, 0.1], ArrowDown: [0, -0.1] }[event.key];
    if (event.ctrlKey || event.metaKey || event.altKey) return;
    if (step) change((look) => turned(look, ...step));
    else if (event.key === "+" || event.key === "=") change((look) => zoomed(look, 1.25));
    else if (event.key === "-") change((look) => zoomed(look, 0.8));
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
      if (event.shiftKey) change((look) => ({ ...look, x: look.x + dx, y: look.y + dy }));
      else change((look) => turned(look, -dx * 0.008, dy * 0.006));
    });
    canvas.addEventListener("pointerup", (event) => {
      const click = drag && drag.moved < CLICK_PIXELS;
      drag = null;
      const now = scene();
      if (click && now) now.pick(under(event, now));
    });
    canvas.addEventListener("pointercancel", () => {
      drag = null;
    });
    canvas.addEventListener("pointerleave", () => point(null));
    canvas.addEventListener("wheel", (event) => {
      event.preventDefault();
      const pixels = event.deltaY * (event.deltaMode ? 16 : 1);
      const [x, y] = [event.offsetX - canvas.clientWidth / 2, event.offsetY - canvas.clientHeight / 2];
      change((look) => zoomed(look, Math.exp(-Math.max(-100, Math.min(100, pixels)) * 0.004), x, y));
    }, { passive: false });
    canvas.addEventListener("keydown", key);
  }

  return {
    draw,
    mark,
    // Another scene, or other blocks: nothing is under the pointer until it moves. Draw it after.
    fresh() {
      pointed = null;
      shapes = [];
      $("map-tip").hidden = true;
      $("map-above").setAttribute("aria-pressed", String(scene()?.look.pitch === ABOVE));
    },
    start() {
      listen($("map-canvas"));
      $("map-above").addEventListener("click", () => change((look) => (look.pitch === ABOVE ? firstLook() : { ...firstLook(), yaw: 0, pitch: ABOVE })));
      $("map-in").addEventListener("click", () => change((look) => zoomed(look, 1.4)));
      $("map-out").addEventListener("click", () => change((look) => zoomed(look, 1 / 1.4)));
      new ResizeObserver(draw).observe($("map-canvas"));
    },
  };
}
