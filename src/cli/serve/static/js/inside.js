// One Python file in the Map view, from the inside: classes are districts and functions are blocks.
// The ground is the lines, the height how many places use it, and the color the complexity, or what a
// change does to it. Names can come from strangers, so they go in as text, hidden characters visible.

import { colorOf, firstLook, plan } from "./city.js";
import { drawArcs, plainPath } from "./impact.js";
import { el, showHidden } from "./render.js";
import { CHANGED, CHOSEN, PICKED, REST, USES } from "./stage.js";

const LISTED = 40; // in one part of the list
const MISSED = "Some calls through objects are missed.";
const NAMED = 6; // functions with a name over them
const MAX_ARCS = 120;

const count = (value, word) => `${value.toLocaleString("en")} ${word}${value === 1 ? "" : "s"}`;

export const canOpen = (path) => path.toLowerCase().endsWith(".py");

export function label(part) {
  if (part.kind === "rest") return "Outside functions";
  return `${showHidden(part.name)}${part.kind === "class" ? " (class)" : ""}`;
}

// The parts as the files of a small city: a class with methods is a folder.
export function blocksOf(parts) {
  const owners = new Set(parts.filter((part) => part.name.includes(".")).map((part) => part.name.split(".")[0]));
  return parts.map((part) => {
    const own = part.kind === "class" && owners.has(part.name) ? `${part.name}/the class itself` : part.name.replace(".", "/") || "outside functions";
    return { ...part, path: own, commits: part.users + part.tests };
  });
}

export function usersText({ users, tests }) {
  const by = [users ? count(users, "place") : "", tests ? count(tests, "test") : ""].filter(Boolean).join(" and ");
  return by ? `Used by ${by}` : "Nothing found that uses it";
}

export function partFacts(part) {
  const change = { new: "New in this change", changed: "Changed" }[part.change];
  return [
    ...(change ? [change] : []),
    `Line ${part.line.toLocaleString("en")}, ${count(part.lines, "line")}, complexity ${part.complexity.toLocaleString("en")}`,
    usersText(part),
    ...(part.tested === false ? ["No test found that leads to it"] : []),
  ];
}

export function insideSummary(data) {
  const parts = [`${showHidden(data.path.split("/").pop())}: ${count(data.lines, "line")}, ${count(data.parts.filter((part) => part.kind === "function").length, "function")}.`];
  const changes = [["new", "new"], ["changed", "changed"]].map(([change, word]) => [data.parts.filter((part) => part.change === change).length, word]);
  const said = [...changes, [data.removed.length, "removed"]].filter(([many]) => many).map(([many, word]) => `${many.toLocaleString("en")} ${word}`);
  if (said.length) parts.push(`${said.join(", ")}.`);
  if (!data.fits || data.cut || data.unplaced.length) parts.push("Not everything was followed.");
  return parts.join(" ");
}

// What the list says at its end, so that a missing use is not taken for a promise.
export function insideNotes(data) {
  const out = [];
  if (!data.fits) out.push("The code here differs too much from the change to show all of it.");
  if (data.unplaced.length) out.push(`Uses can be missing, because these could not be followed: ${data.unplaced.slice(0, 5).map(showHidden).join(", ")}${data.unplaced.length > 5 ? ", …" : ""}`);
  if (data.cut) out.push("There is more than was read or is shown.");
  out.push(MISSED);
  return out;
}

export function partQuestion(part, path, source) {
  const what = part.kind === "rest" ? `the code outside functions in ${plainPath(path)}` : `${showHidden(part.name)} in ${plainPath(path)}`;
  if (part.change) {
    const change = source.startsWith("pr:") ? `Pull request #${source.slice(3)}` : source === "branch" ? "This branch" : "My uncommitted change";
    const users = part.used_by.slice(0, 3).map(([file, who]) => (who ? `${showHidden(who)} in ${plainPath(file)}` : plainPath(file)));
    return `${change} ${part.change === "new" ? "adds" : "touches"} ${what}. Look at the change and say what can go wrong${users.length ? `, also for what uses it, such as ${users.join(", ")}` : ""}.`;
  }
  const test = part.tested === false ? " No test seems to lead to it, so say what is worth testing first." : "";
  return `Read ${what} and explain what it does and what makes it risky to change.${test}`;
}

// A row of the list beside the map. mark(on) says that the row is pointed at.
export function listRow({ name, title, more = [], why = "", muted = false, go, mark = () => {} }) {
  const row = document.createElement("li");
  const show = el("button", muted ? "outside" : "");
  show.type = "button";
  show.title = title;
  show.append(el("span", "name", `\u200e${name}\u200e`), ...more);
  if (why) show.append(el("span", "why", why));
  show.addEventListener("click", go);
  for (const type of ["pointerenter", "focus"]) show.addEventListener(type, () => mark(true));
  for (const type of ["pointerleave", "blur"]) show.addEventListener(type, () => mark(false));
  row.appendChild(show);
  return row;
}

// The rows of one part of the list under a heading, which says how many there are.
export function section(title, rows, total = rows.length) {
  return rows.length ? [el("li", "heading", `${title} (${total.toLocaleString("en")})`), ...rows] : [];
}

// stage() is the drawing, get and ask are the map's, diffOf(path) gives what opens the diff of a file
// or null, back() names where closing leads, closed() goes there, report(error) shows an error,
// current() is whose changes are chosen now.
export function createInside({ stage, get, ask, diffOf, back = () => "← City", current, closed, report }) {
  const $ = (id) => document.getElementById(id);
  let shown = null; // { data, source, parts, scene }
  let picked = null;
  let asking = 0; // which reading is the latest
  let opening = null; // the path and the name of the part, while a file is read

  // Reads a file and shows it. name: the part to choose in it.
  async function open(path, source, name = null) {
    const turn = (asking += 1);
    opening = { path, name };
    $("map-sum").textContent = `Looking inside ${showHidden(path)}…`;
    let data;
    try {
      data = await get(`inside?path=${encodeURIComponent(path)}&source=${encodeURIComponent(source)}`);
    } catch (error) {
      if (turn !== asking) return;
      close();
      report(error);
      return;
    }
    if (turn !== asking) return;
    opening = null;
    const before = shown?.data.path === data.path ? shown : null;
    const parts = blocksOf(data.parts);
    const wanted = name ?? (before && picked ? picked.name : null);
    shown = { data, source, parts, scene: sceneOf(data, parts) };
    if (before) shown.scene.look = before.scene.look; // the same file read again stays where it is
    // A name that has no block, such as a constant, belongs to what is outside functions.
    picked = wanted === null ? null : parts.find((part) => part.name === wanted) || (name === null ? null : parts.find((part) => part.kind === "rest")) || null;
    stage().fresh();
    frame(true);
    show();
  }

  function sceneOf(data, parts) {
    const links = data.links.map(([from, to]) => [parts[from], parts[to]]);
    const changed = new Set(parts.filter((part) => part.change));
    const using = new Set(links.filter(([from, to]) => changed.has(to) && !changed.has(from)).map(([from]) => from));
    const lit = (part) => changed.has(part) || using.has(part);
    return {
      city: plan(parts, data.path.split("/").pop()),
      look: firstLook(),
      district: "",
      links,
      changed,
      using,
      color(part) {
        if (!changed.size) return part === picked ? PICKED : colorOf(part.complexity);
        if (changed.has(part)) return CHANGED;
        return using.has(part) ? USES : part === picked ? CHOSEN : REST;
      },
      outlined: (part) => part === picked && changed.size > 0,
      lit,
      anyLit: () => changed.size > 0,
      lines(pen, over, pointed) {
        const of = links.filter(([from, to]) => [from, to].includes(pointed || picked));
        const all = changed.size ? links.filter(([, to]) => changed.has(to)) : links;
        const some = (of.length ? of : all).filter(([from, to]) => over(from) && over(to)).slice(0, MAX_ARCS);
        drawArcs(pen, USES, of.length > 0, some.map(([from, to]) => [over(from), over(to)]));
      },
      names(pointed) {
        const most = [...(changed.size ? changed : parts)].sort((a, b) => b.commits - a.commits || b.lines - a.lines).slice(0, NAMED);
        return [...new Set([pointed, picked, ...most].filter(Boolean))].map((part) => [part, label(part).split(".").pop(), changed.has(part) ? "#ffb38f" : using.has(part) || !changed.size ? PICKED : CHOSEN, 16]);
      },
      about: (part) => [label(part), ...partFacts(part)],
      opens: () => true,
      pick,
    };
  }

  // What the page shows differently while a file is open.
  function frame(open) {
    $("map-back").hidden = !open;
    $("map-back").textContent = back();
    if (!open) {
      $("map-by-part").hidden = $("map-diff").hidden = true;
      return;
    }
    $("map-canvas").setAttribute("aria-label", "A file as a city: every block is a function. Arrow keys turn it, plus and minus zoom, Escape goes back.");
    const isLit = shown.scene.changed.size > 0;
    $("map-ground").textContent = "Ground: lines";
    $("map-since").textContent = "Height: places that use it";
    $("map-folders").hidden = true;
    $("map-by-folder").hidden = true;
    $("map-by-color").hidden = isLit;
    $("map-by-part").hidden = !isLit;
    $("map-by-change").hidden = true;
  }

  function show() {
    const { data, parts, scene } = shown;
    $("map-sum").textContent = insideSummary(data);
    const rows = picked ? around(picked, scene.links) : overview(data, parts, scene);
    $("map-list-name").textContent = picked ? label(picked) : "Functions";
    const box = $("map-files");
    const focused = box.contains(document.activeElement);
    box.replaceChildren(...rows);
    box.scrollTop = 0;
    if (focused) (box.querySelector("button") || $("map-canvas")).focus({ preventScroll: true });
    $("map-card").hidden = !picked;
    if (picked) {
      $("map-card-name").textContent = label(picked);
      $("map-card-facts").replaceChildren(...partFacts(picked).map((text) => el("span", "", text)));
      $("map-ask").textContent = picked.change ? "Ask what can go wrong" : "Ask about this code";
      $("map-inside").hidden = true;
      $("map-diff").hidden = !(picked.change && diffOf(data.path));
    }
    stage().draw();
  }

  function rowOf(part, why = "") {
    const name = label(part);
    return listRow({ name, title: [name, ...partFacts(part)].join(". "), why, go: () => pick(part), mark: (on) => stage().mark(on ? part : null) });
  }

  function overview(data, parts, scene) {
    const most = [...parts].sort((a, b) => b.commits - a.commits || b.complexity - a.complexity);
    const hard = [...parts].sort((a, b) => b.complexity - a.complexity || b.lines - a.lines);
    const list = (title, some, why) => section(title, some.slice(0, LISTED).map((part) => rowOf(part, why(part))), some.length);
    const size = (part) => `complexity ${part.complexity.toLocaleString("en")}, ${count(part.lines, "line")}`;
    return [
      ...list("New and changed", most.filter((part) => part.change), (part) => `${part.change}. ${usersText(part)}`),
      ...section("Removed", data.removed.slice(0, LISTED).map((name) => el("li", "muted", showHidden(name))), data.removed.length),
      ...list("Uses what changed", most.filter((part) => scene.using.has(part)), size),
      ...list("No test found", hard.filter((part) => part.tested === false && part.kind === "function"), size),
      ...list("Most used", most.filter((part) => part.commits), usersText),
      ...insideNotes(data).map((text) => el("li", "muted", text)),
    ];
  }

  // Who uses a part, also from other files, and what it uses in this one.
  function around(part, links) {
    const { data, parts } = shown;
    const users = part.used_by.map(([path, who, sure]) => {
      const here = path === data.path && parts.find((other) => other.name === who);
      const why = sure ? "" : "may use it";
      if (here) return rowOf(here, why);
      const name = showHidden(who) || "The file";
      return listRow({ name, title: `${name} in ${showHidden(path)}`, why: `${showHidden(path)}${why ? `, ${why}` : ""}`, go: () => open(path, current(), who) });
    });
    const uses = links.filter(([from]) => from === part).map(([, to]) => rowOf(to));
    const all = listRow({ name: "← All functions", title: "All functions", go: () => pick(null) });
    return [all, ...section("Used by", users, part.commits), ...section("Uses in this file", uses.slice(0, LISTED), uses.length), ...(users.length ? [] : [el("li", "muted", MISSED)])];
  }

  function pick(part) {
    picked = part;
    show();
  }

  function close() {
    asking += 1;
    shown = picked = opening = null;
    stage().fresh();
    frame(false);
    closed();
  }

  return {
    open,
    close,
    pick,
    isOpen: () => Boolean(shown),
    isBusy: () => Boolean(shown || opening), // also while the first file is read
    // Drops a file that is on its way while none shows yet.
    stop() {
      if (shown || !opening) return;
      asking += 1;
      opening = null;
    },
    // What lies under the file changed, and so where closing it leads.
    rename: () => shown && ($("map-back").textContent = back()),
    scene: () => shown?.scene || null,
    // Reads the open file again, or the one that is being opened, with other changes.
    again(source) {
      if (opening) open(opening.path, source, opening.name);
      else if (shown) open(shown.data.path, source);
    },
    ask: () => picked && ask(partQuestion(picked, shown.data.path, shown.source)),
    diff: () => shown && diffOf(shown.data.path)?.(),
  };
}
