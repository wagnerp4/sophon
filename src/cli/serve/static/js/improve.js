// What to improve in the project, in the Map view: complicated functions, large files and uses between
// folders that go against the others. The files with something light up in the city, and the card
// hands a finding to Sophon. Names can come from strangers, so they go in as text, hidden characters visible.

import { arrowLabel, arrowPlace } from "./folders.js";
import { plainPath } from "./impact.js";
import { canOpen, listRow, section } from "./inside.js";
import { el, showHidden } from "./render.js";
import { CHANGED, PICKED, REST, legend } from "./stage.js";

const LISTED = 40;
const NAMED = 6; // files with a name in the city

const count = (value, word) => `${value.toLocaleString("en")} ${word}${value === 1 ? "" : "s"}`;
const isUse = (found) => found.places !== undefined;
const isFile = (found) => found.kind === "file";
const filesOf = (found) => (isUse(found) ? [...new Set(found.places.map((place) => place[0]))] : [found.path]);

export const findingLabel = (found) => (isUse(found) ? arrowLabel(found) : isFile(found) ? showHidden(found.path) : showHidden(found.name) || "Outside functions");

export function findingFacts(found) {
  if (isUse(found)) return [count(found.count, "use"), "Against the way of the other uses: it closes a circle"];
  if (isFile(found)) return [count(found.lines, "line"), `Changed in ${count(found.commits, "commit")}`];
  return [
    `Complexity ${found.complexity.toLocaleString("en")}, ${count(found.lines, "line")}`,
    `Its file changed in ${count(found.commits, "commit")}`,
    ...(found.more ? [`${found.more.toLocaleString("en")} more like it in this file`] : []),
  ];
}

export function improveSummary(data) {
  const parts = [count(data.functions.length, "complicated function"), count(data.files.length, "large file"), `${count(data.uses.length, "use")} against the others`];
  return `${parts.join(", ")}.${data.cut || data.unplaced.length ? " Not everything was read or is listed." : ""}`;
}

export function improveNotes(data) {
  const out = [];
  if (data.unplaced.length) out.push(`Something can be missing, because these could not be parsed: ${data.unplaced.slice(0, 5).map(showHidden).join(", ")}${data.unplaced.length > 5 ? ", …" : ""}`);
  if (data.cut) out.push("There is more than was read or is listed.");
  out.push("These are counts, not mistakes. Tests are left out; functions and uses are Python only.");
  return out;
}

// The task for the message box. It asks for a plan first, because what stands out can be fine as it is.
export function improveTask(found) {
  const steps = "Do not edit anything yet.";
  if (isUse(found)) {
    const [user, used] = [found.user, found.used].map((name) => plainPath([found.folder, name].filter(Boolean).join("/")));
    return `${user} uses ${used}, against the way of the other uses, in ${count(found.count, "place")}, ${arrowPlace(found)}. This closes a circle between the folders. Find all of these uses, say whether that is a problem here, and propose the smallest change that ends it, such as moving the shared code to where both can use it. ${steps}`;
  }
  const often = `changed in ${count(found.commits, "commit")} lately`;
  if (isFile(found)) return `${plainPath(found.path)} has ${count(found.lines, "line")} and ${often}. Read how it is built, say which parts belong together, and propose which one to move into a file of its own first, and what would have to change for that. ${steps}`;
  return `${found.kind === "rest" ? "The code outside functions" : showHidden(found.name)} in ${plainPath(found.path)} (line ${found.line}) has a complexity of ${found.complexity.toLocaleString("en")} in ${count(found.lines, "line")}, and its file ${often}. Say which tests cover it and what they miss, then propose how to split it in small steps that keep what it does. ${steps}`;
}

// town is the scene of the city, blockOf(path) the file in it or undefined. openFile(path, name) and
// openFolders(use) go to where a finding is. refresh() and report() are as for the folders.
export function createImprove({ stage, get, ask, town, blockOf, openFile, openFolders, refresh, report }) {
  const $ = (id) => document.getElementById(id);
  let data = null;
  let picked = null;
  let asking = 0; // which reading is the latest
  let isOpening = false;
  let place = 0; // how far down the list was when something else opened from it
  let marked = new Map(); // file in the city -> what was found in it

  async function open() {
    const turn = (asking += 1);
    isOpening = true;
    $("map-sum").textContent = "Looking for what to improve…";
    let found;
    try {
      found = await get("improve");
    } catch (error) {
      if (turn !== asking) return;
      isOpening = false;
      refresh();
      report(error);
      return;
    }
    if (turn !== asking) return;
    isOpening = false;
    data = found;
    // What is chosen now, not when the reading began.
    if (picked) picked = all().find((other) => findingLabel(other) === findingLabel(picked) && other.path === picked.path && other.folder === picked.folder) || null;
    refresh();
  }

  const all = () => [...data.functions, ...data.files, ...data.uses];
  const blocks = (some) => new Set(some.flatMap(filesOf).map(blockOf).filter(Boolean));

  const isPicked = (file) => Boolean(picked && marked.get(file)?.includes(picked));

  const scene = {
    get city() { return town.city; },
    get look() { return town.look; },
    set look(value) { town.look = value; },
    district: town.district,
    color: (file) => (isPicked(file) ? PICKED : marked.has(file) ? CHANGED : REST),
    outlined: isPicked,
    lit: (file) => marked.has(file),
    anyLit: () => marked.size > 0,
    lines() {},
    names(pointed) {
      const chosen = picked ? [...blocks([picked])] : [];
      const first = [...blocks([...data.functions, ...data.files])].slice(0, NAMED);
      return [...new Set([marked.has(pointed) ? pointed : null, ...chosen, ...first].filter(Boolean))].map((file) => [file, file.path.split("/").pop(), chosen.includes(file) ? PICKED : "#ffb38f", 20]);
    },
    about(file) {
      const here = marked.get(file) || [];
      return [showHidden(file.path), ...here.slice(0, 4).map((found) => (isUse(found) || !isFile(found) ? `${findingLabel(found)}: ${findingFacts(found)[0]}` : findingFacts(found)[0])), ...(here.length > 4 ? [`and ${here.length - 4} more`] : [])];
    },
    opens: (file) => marked.has(file),
    pick: (file) => pick(marked.get(file)?.[0] || null),
  };

  function show() {
    marked = new Map();
    for (const found of all()) for (const file of blocks([found])) marked.set(file, [...(marked.get(file) || []), found]);
    stage().fresh();
    $("map-back").hidden = false;
    $("map-back").textContent = "← City";
    $("map-folders").hidden = $("map-improve").hidden = true;
    $("map-canvas").setAttribute("aria-label", "The code as a city: the files with something to improve light up. Arrow keys turn it, plus and minus zoom, Escape goes back.");
    $("map-ground").textContent = "Ground: lines";
    $("map-since").textContent = "Height: commits";
    legend("map-by-work");
    $("map-sum").textContent = improveSummary(data);
    $("map-list-name").textContent = "What to improve";
    const box = $("map-files");
    const [top, title] = [box.children[0]?.isFinding ? box.scrollTop : place, box.contains(document.activeElement) ? document.activeElement.title : null];
    const rows = list();
    rows[0].isFinding = true; // the list that is there next time is this one
    box.replaceChildren(...rows);
    box.scrollTop = top;
    if (title !== null) (rows.map((row) => row.firstChild).find((button) => button?.title === title) || box.querySelector("button") || $("map-canvas")).focus({ preventScroll: true });
    pick(picked);
  }

  function list() {
    const row = (found) => {
      const [name, facts] = [findingLabel(found), findingFacts(found)];
      const why = [...facts.slice(0, 2), ...(isFile(found) ? [] : [showHidden(found.path)])];
      const made = listRow({ name, title: [name, ...facts, ...(found.path ? [showHidden(found.path)] : [])].join(". "), why: (isUse(found) ? [facts[0], showHidden(found.folder)].filter(Boolean) : why).join(". "), go: () => pick(found), mark: (on) => stage().mark((on && [...blocks([found])][0]) || null) });
      made.found = found;
      return made;
    };
    const some = (title, found) => section(title, found.slice(0, LISTED).map(row), found.length);
    const rows = [...some("Complicated functions", data.functions), ...some("Large files", data.files), ...some("Against the others", data.uses)];
    return [...(rows.length ? rows : [el("li", "muted", "Nothing stands out here.")]), ...improveNotes(data).map((text) => el("li", "muted", text))];
  }

  function pick(found) {
    picked = found;
    for (const row of $("map-files").children) if (row.found) row.firstChild.setAttribute("aria-pressed", String(row.found === found));
    $("map-card").hidden = !found;
    if (found) {
      $("map-card-name").textContent = findingLabel(found);
      const where = isUse(found) ? [] : isFile(found) ? [] : [`${showHidden(found.path)}, line ${found.line.toLocaleString("en")}`];
      $("map-card-facts").replaceChildren(...[...where, ...findingFacts(found)].map((text) => el("span", "", text)));
      $("map-inside").textContent = isUse(found) ? "Show the folders" : "Look inside";
      $("map-inside").hidden = !isUse(found) && !canOpen(found.path);
      $("map-ask").textContent = "Hand to Sophon";
    }
    stage().draw();
  }

  function stop() {
    if (!isOpening) return;
    asking += 1;
    isOpening = false;
  }

  return {
    open,
    show,
    isOpen: () => Boolean(data),
    isBusy: () => Boolean(data || isOpening),
    scene: () => (data && town.city ? scene : null),
    stop,
    again: () => (data || isOpening) && open(),
    close() {
      if (!data && !isOpening) return;
      stop();
      data = picked = null;
      place = 0;
      $("map-back").hidden = $("map-by-work").hidden = true;
      refresh();
    },
    // Goes to the code of the chosen finding.
    enter() {
      if (!picked) return;
      place = $("map-files").scrollTop;
      if (isUse(picked)) openFolders(picked);
      else openFile(picked.path, isFile(picked) ? null : picked.name);
    },
    ask: () => picked && ask(improveTask(picked)),
  };
}
