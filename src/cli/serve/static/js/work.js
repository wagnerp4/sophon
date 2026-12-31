// Sophon at work, in the Map view: the files that it read and edited in the open chat light up while it
// works. It knows them from the chat's own tool calls, so the engine is not asked. File names can come
// from strangers, so they go in as text, hidden characters visible.

import { drawArcs } from "./impact.js";
import { canOpen, listRow, section } from "./inside.js";
import { READ_TOOLS, WRITE_TOOLS } from "./model.js";
import { el, showHidden } from "./render.js";
import { CHANGED, PICKED, REST, choices, legend } from "./stage.js";

const SHELL_TOOLS = new Set(["shell_exec", "shell"]);
const READ = "#4f7fd6";
const LISTED = 40; // in one part of the list
const NAMED = 5; // files with a name in the city, besides those in use
const TRAIL = 6; // steps from file to file that are drawn
const STEPS_READ = 50; // calls of one file that are looked at for them
const NOTE = "Files that a command reads or writes are not known here.";

const times = (value) => (value === 1 ? "once" : `${value.toLocaleString("en")} times`);
const files = (value) => `${value.toLocaleString("en")} file${value === 1 ? "" : "s"}`;

// A path as seen from the top of the project, or as it is when it lies elsewhere. "" is the top.
export function inProject(path, root) {
  const top = root.replace(/\/+$/, "");
  const inside = Boolean(top) && path.startsWith(`${top}/`);
  const rest = inside ? path.slice(top.length).replace(/^\/+/, "") : path;
  const parts = [];
  for (const part of rest.split("/")) {
    if (part === "..") {
      if (!parts.length || parts.at(-1) === "..") return path;
      parts.pop();
    } else if (part !== "." && (part || (!parts.length && path.startsWith("/") && !inside))) parts.push(part);
  }
  return parts.join("/");
}

// The files that Sophon used in a chat, the one used last first. find(path) gives the block of a path.
// { path, block, reads, edits, proposed, failed, now, uses }; now is "read" or "edit" while it happens,
// or "ask" while the user is asked about it; uses are the numbers of its calls.
export function workOf({ items, running, root }, find = () => null) {
  const found = new Map();
  // A call of an earlier turn whose end never came is not in use any more.
  const turn = running ? items.findLastIndex((item) => item.kind === "user") : items.length;
  for (const [at, item] of items.entries()) {
    const writes = WRITE_TOOLS.has(item.name);
    if (item.kind !== "tool" || !(writes || READ_TOOLS.has(item.name)) || typeof item.args?.path !== "string" || !item.args.path) continue;
    const seen = inProject(item.args.path, root);
    const applied = item.name === "write_file" || item.result?.startsWith("applied:");
    // An edit that changes nothing, or drops a proposal, is done too. The top is a folder.
    if (!seen || (writes && item.status === "done" && !applied && !item.result?.startsWith("pending "))) continue;
    const block = find(seen);
    const path = block ? block.path : seen;
    const file = found.get(path) || { path, block, reads: 0, edits: 0, proposed: 0, failed: 0, now: "", uses: [] };
    found.delete(path); // the one used last is the last one in the map
    found.set(path, file);
    file.uses.push(at);
    if (item.status === "running") {
      if (at < turn) file.failed += 1;
      else file.now = item.waiting ? "ask" : writes ? "edit" : "read";
    } else if (item.status !== "done") file.failed += 1;
    else if (!writes) file.reads += 1;
    else if (applied) file.edits += 1;
    else file.proposed += 1;
  }
  return [...found.values()].reverse();
}

export function workFacts(file) {
  return [
    ...(file.now ? [{ edit: "Sophon is editing it now", read: "Sophon is reading it now", ask: "Waits for your answer in the chat" }[file.now]] : []),
    ...(file.edits ? [`Edited ${times(file.edits)}`] : []),
    ...(file.proposed ? [`An edit was proposed ${times(file.proposed)}`] : []),
    ...(file.reads ? [`Read ${times(file.reads)}`] : []),
    ...(file.failed ? [`Not done ${times(file.failed)}`] : []),
  ];
}

// The last steps from file to file, the newest first. Each is a block.
export function stepsOf(work) {
  const uses = work.flatMap((file) => (file.block ? file.uses.slice(-STEPS_READ).map((at) => [at, file.block]) : []));
  const way = uses.sort((a, b) => b[0] - a[0]).map(([, block]) => block);
  return way.filter((block, at) => block !== way[at - 1]).slice(0, TRAIL + 1);
}

export function workSummary(work, { items, running }) {
  const [edited, read] = [work.filter((file) => file.edits).length, work.filter((file) => file.reads).length];
  const so = work.length ? `${files(read)} read, ${files(edited)} edited.` : "No file read or edited yet.";
  if (!running) return so;
  const now = items.slice(items.findLastIndex((item) => item.kind === "user") + 1).findLast((item) => item.kind === "tool" && item.status === "running");
  const file = work.find((entry) => entry.now);
  const doing = items.some((item) => item.kind === "approval" && item.state === "pending")
    ? "Sophon needs your answer in the chat"
    : file
      ? `${file.now === "edit" ? "Editing" : "Reading"} ${showHidden(file.path)}`
      : now ? (SHELL_TOOLS.has(now.name) ? "Running a command" : "Using a tool") : "Thinking";
  return `${doing}. ${so}`;
}

// town is the scene of the city, chat() the open chat as { id, items, running, root }. openFile(path)
// looks inside a file; covered() says whether another view lies over this one, refresh() draws what
// shows now.
export function createWork({ stage, town, chat, openFile, covered, refresh }) {
  const $ = (id) => document.getElementById(id);
  let isOpen = false;
  let work = [];
  let latest = null; // the block used last while Sophon works; most reads are over at once
  let blocks = new Map(); // file in the city -> what Sophon did with it
  let steps = []; // the blocks of the last steps, the newest first
  let picked = ""; // the path of the chosen file
  let place = 0; // how far down the list was when the inside of a file opened from it
  let shown = ""; // what is on the page, to draw only what is new
  let owner = null; // whose list shows

  // The engine takes a path as it is, from the top of the project, so nothing is guessed here. Kept for
  // one city, because the page asks again with every word of a reply.
  let known = { city: null, files: new Map() };
  function find(path) {
    if (known.city !== town.city) known = { city: town.city, files: new Map((town.city?.blocks || []).map(({ file }) => [file.path, file])) };
    return known.files.get(path) || null;
  }

  function colorFor(file) {
    const did = blocks.get(file);
    if (!did) return REST;
    if (did.now) return PICKED;
    return did.edits || did.proposed ? CHANGED : READ;
  }

  const scene = {
    get city() { return town.city; },
    get look() { return town.look; },
    set look(value) { town.look = value; },
    district: town.district,
    color: colorFor,
    outlined: (file) => blocks.has(file) && (file === latest || blocks.get(file).path === picked),
    lit: (file) => blocks.has(file),
    anyLit: () => blocks.size > 0,
    // The way from file to file, the last steps only.
    lines(pen, over) {
      const way = steps.map(over).filter(Boolean); // a city that was just read again has other blocks
      drawArcs(pen, PICKED, false, way.slice(1).map((from, at) => [from, way[at]]));
    },
    names(pointed) {
      const here = work.filter((file) => file.block);
      const some = [...here.filter((file) => file.now || file.path === picked), ...here.slice(0, NAMED)].map((file) => file.block);
      return [...new Set([blocks.has(pointed) ? pointed : null, ...some].filter(Boolean))].map((file) => [file, file.path.split("/").pop(), blocks.get(file).now ? PICKED : "#e8ebf1", 20]);
    },
    about: (file) => [showHidden(file.path), ...(blocks.has(file) ? workFacts(blocks.get(file)) : [])],
    opens: (file) => blocks.has(file),
    pick: (file) => pick(blocks.get(file)?.path || ""),
  };

  function read() {
    const now = chat();
    work = workOf(now, find);
    steps = stepsOf(work);
    latest = (now.running && steps[0]) || null;
    blocks = new Map(work.filter((file) => file.block).map((file) => [file.block, file]));
    if (!work.some((file) => file.path === picked)) picked = "";
    return now;
  }

  const lookOf = (now) => JSON.stringify([now.id, now.running, workSummary(work, now), work.map((file) => [file.path, workFacts(file)])]);

  function show() {
    const now = read();
    stage().fresh();
    $("map-back").hidden = false;
    $("map-back").textContent = "← City";
    choices(false);
    $("map-canvas").setAttribute("aria-label", "The code as a city: the files that Sophon reads and edits light up. Arrow keys turn it, plus and minus zoom, Escape goes back.");
    $("map-ground").textContent = "Ground: lines";
    $("map-since").textContent = "Height: commits";
    $("map-inside").textContent = "Look inside";
    $("map-ask").textContent = "Ask about this file";
    legend("map-by-work-now");
    $("map-list-name").textContent = "Sophon at work";
    fill(now);
  }

  function fill(now) {
    shown = lookOf(now);
    $("map-sum").textContent = workSummary(work, now);
    const box = $("map-files");
    const [top, focused] = [owner === now.id && box.children[0]?.isWork ? box.scrollTop : owner === now.id ? place : 0, [...box.children].find((row) => row.file && row.firstChild === document.activeElement)?.file];
    const rows = list();
    rows[0].isWork = true; // else the list of another view was there
    owner = now.id;
    box.replaceChildren(...rows);
    box.scrollTop = top;
    if (focused) (rows.find((row) => row.file === focused)?.firstChild || $("map-canvas")).focus({ preventScroll: true });
    pick(picked);
  }

  function list() {
    const row = (file) => {
      const name = showHidden(file.path);
      const facts = workFacts(file);
      const made = listRow({ name, title: `${name}${file.block ? "" : " (not in the city)"}: ${facts.join(". ")}`, why: facts.join(". "), muted: !file.block, go: () => pick(file.path), mark: (on) => stage().mark((on && file.block) || null) });
      made.file = file.path;
      return made;
    };
    const some = (title, those) => section(title, those.slice(0, LISTED).map(row), those.length);
    const touched = (file) => file.edits || file.proposed;
    const rest = work.filter((file) => !file.now);
    const rows = [
      ...some("Now", work.filter((file) => file.now)),
      ...some("Edited", rest.filter(touched)),
      ...some("Read", rest.filter((file) => !touched(file) && file.reads)),
      ...some("Not done", rest.filter((file) => !touched(file) && !file.reads)),
    ];
    return [...(rows.length ? rows : [el("li", "muted", "Files show here as soon as Sophon reads or edits them.")]), el("li", "muted", NOTE)];
  }

  function pick(path) {
    picked = path;
    const file = work.find((entry) => entry.path === path);
    for (const row of $("map-files").children) if (row.file) row.firstChild.setAttribute("aria-pressed", String(row.file === path));
    $("map-card").hidden = !file;
    if (file) {
      $("map-card-name").textContent = showHidden(file.path);
      $("map-card-facts").replaceChildren(...[...(file.block ? [] : ["Not in the city"]), ...workFacts(file)].map((text) => el("span", "", text)));
      $("map-inside").hidden = !file.block || !canOpen(file.path);
      $("map-look").dataset.file = file.path; // the page opens what has a data-file
    }
    stage().draw();
  }

  return {
    show,
    isOpen: () => isOpen,
    scene: () => (isOpen && town.city ? scene : null),
    open() {
      isOpen = true;
      refresh();
    },
    // The chat went on, or another one is open.
    follow() {
      if (!isOpen || covered()) return;
      const now = read();
      if (lookOf(now) !== shown) fill(now);
    },
    close() {
      if (!isOpen) return;
      isOpen = false;
      picked = shown = "";
      owner = null;
      place = 0;
      $("map-back").hidden = true;
      refresh();
    },
    enter() {
      if (!picked) return;
      place = $("map-files").scrollTop;
      openFile(picked);
    },
    picked: () => picked,
  };
}
