// What a change can break, in words and as places in the city. The engine finds it (GET impact);
// names come from code that can be a stranger's, so they are only ever set as text.

import { showHidden } from "./render.js";
import { summary } from "./review.js";

const REASONS = 3; // shown for one file
const count = (value, word) => `${value.toLocaleString("en")} ${word}${value === 1 ? "" : "s"}`;

// An @name in a message attaches that file, so an @ in a path is written out like hidden characters.
export function plainPath(path) {
  return showHidden(path).replace(/[\t\n]/g, " ").replace(/(?<![\w/\\])@/g, "\\u0040");
}

// Which files of the city a change touches: file -> its place in the change. The city can show one
// folder of the checkout, while a change names files from the top. A renamed file still has its old
// name in the city when the change is not checked out.
export function litBy(changed, files, folder) {
  const start = folder ? `${folder}/` : "";
  const at = new Map(files.map((file) => [start + file.path, file]));
  const lit = new Map();
  const found = new Set();
  for (const name of ["path", "old_path"]) {
    changed.forEach((change, index) => {
      const file = at.get(change[name]);
      if (!file || lit.has(file) || found.has(index)) return;
      lit.set(file, index);
      found.add(index);
    });
  }
  return lit;
}

export function changesSummary(data, lit) {
  const outside = data.files.length - lit.size;
  return `${summary(data)}.${outside ? ` ${outside.toLocaleString("en")} not in the city.` : ""}`;
}

export function reason([who, what, , sure, removed]) {
  return `${showHidden(who) || "The file"} ${sure ? "uses" : "may use"} ${showHidden(what)}${removed ? ", which is removed" : ""}`;
}

export function reasons(use) {
  const more = use.total - REASONS;
  return [...use.calls.slice(0, REASONS).map(reason), ...(more > 0 ? [`and ${more.toLocaleString("en")} more`] : [])];
}

// Sorts what the engine found by what it means for a reader. changed: the paths in the change.
export function sorted(found, changed) {
  const outside = found.uses.filter((use) => !changed.has(use.path));
  return {
    code: outside.filter((use) => !use.test),
    tests: outside.filter((use) => use.test),
    inside: found.uses.filter((use) => changed.has(use.path)),
  };
}

export function usesSummary(found, changed) {
  if (!found) return "Looking for what uses it…";
  if (found.error) return "What uses it could not be read.";
  const { code, tests, inside } = sorted(found, changed);
  const partly = found.cut || found.unplaced.length ? " Not everything was followed." : "";
  const parts = [code.length ? count(code.length, "file") : "", tests.length ? count(tests.length, "test file") : ""].filter(Boolean);
  if (!parts.length && inside.length) return `Found uses only in the changed files.${partly}`;
  if (!parts.length && !found.touched && partly) return "The changed code could not be followed here.";
  if (!parts.length) return `${found.touched ? "Nothing found that uses it." : "No Python code changed that others could use."}${partly}`;
  return `${parts.join(" and ")} ${code.length + tests.length === 1 ? "uses" : "use"} it.${partly}`;
}

// What the list says at its end, so that a short list is not taken for a promise.
export function caveats(found) {
  if (found.error) return [showHidden(found.error)];
  const out = [];
  if (found.unplaced.length) out.push(`Not followed fully, because the code here differs or cannot be parsed: ${found.unplaced.slice(0, 5).map(showHidden).join(", ")}${found.unplaced.length > 5 ? ", …" : ""}`);
  if (found.cut) out.push("There is more than was read.");
  out.push("Only Python is followed, and some calls through objects are missed.");
  return out;
}

export function useQuestion(use, source) {
  const change = source.startsWith("pr:") ? `Pull request #${source.slice(3)}` : source === "branch" ? "This branch" : "My uncommitted change";
  const [who, what, path, sure, removed] = use.calls[0];
  const user = who ? `${showHidden(who)} in ${plainPath(use.path)}` : plainPath(use.path);
  return `${change} ${removed ? "removes" : "touches"} ${showHidden(what)} in ${plainPath(path)}, and ${user} ${sure ? "uses" : "may use"} it. Look at the change and at both places, and say whether it can break there.`;
}

// Lines from who uses something to what it uses; the dot is at that end.
export function drawArcs(pen, color, strong, lines) {
  pen.save();
  pen.strokeStyle = pen.fillStyle = color;
  pen.lineWidth = strong ? 1.8 : 1;
  pen.globalAlpha = strong ? 0.95 : 0.45;
  for (const [[ax, ay], [bx, by]] of lines) {
    pen.beginPath();
    pen.moveTo(ax, ay);
    pen.quadraticCurveTo((ax + bx) / 2, (ay + by) / 2 - 24 - Math.hypot(ax - bx, ay - by) * 0.25, bx, by);
    pen.stroke();
    pen.beginPath();
    pen.arc(bx, by, 3, 0, 7);
    pen.fill();
  }
  pen.restore();
}
