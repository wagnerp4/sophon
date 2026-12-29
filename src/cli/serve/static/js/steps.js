// A change block by block in the Map view: one function after the other, what can break most first.
// The city shows where a block is and what uses it; the panel below it shows its lines, takes a note
// and goes on. Names and lines can come from strangers, so they go in as text, hidden characters visible.

import { drawArcs, plainPath } from "./impact.js";
import { canOpen, listRow, section } from "./inside.js";
import { el, showHidden } from "./render.js";
import { counts, diffTable } from "./review.js";
import { CHANGED, REST, USES, choices, legend } from "./stage.js";

const SEEN = "#4f7fd6";
const USERS = 5; // named in the panel
const NAMED = 6; // users with a name in the city

const count = (value, word) => `${value.toLocaleString("en")} ${word}${value === 1 ? "" : "s"}`;
// A path can be deleted and added in one change, as a link that becomes a file.
const idOf = (step) => JSON.stringify([step.path, step.kind, step.name || (step.kind === "file" && step.change === "removed")]);
// What was looked at: other lines at the same place are another block.
const contentOf = (step) => JSON.stringify([idOf(step), step.change, step.note, step.hunks.map((hunk) => hunk.lines.map((line) => line[0] + line[3]))]);

export function stepLabel(step) {
  if (step.kind === "file") return "The whole file";
  if (step.kind === "rest") return "Outside functions";
  return `${showHidden(step.name)}${step.kind === "class" ? " (class)" : ""}`;
}

export const isBreaking = (step) => step.used_by.some((use) => use[4]);

export function stepFacts(step) {
  const users = [step.users ? count(step.users, "place") : "", step.tests ? count(step.tests, "test") : ""].filter(Boolean).join(" and ");
  return [
    ...(step.isLeft ? ["No longer in the change"] : []),
    { new: "New", changed: "Changed", removed: "Removed" }[step.change],
    ...(isBreaking(step) ? ["Something removed is still used"] : []),
    ...(step.complexity > 1 ? [`Complexity ${step.complexity.toLocaleString("en")}`] : []),
    ...(users ? [`Used by ${users}`] : []),
    ...(step.tested === false ? ["No test found that leads to it"] : []),
    ...(step.note ? [showHidden(step.note)] : []),
  ];
}

export const useText = ([path, who, what, sure, gone]) => `${showHidden(who) || "The file"} in ${showHidden(path)} ${sure ? "uses" : "may use"} ${showHidden(what)}${gone ? ", which is removed" : ""}`;

const changeName = (source) => (source.startsWith("pr:") ? `pull request #${source.slice(3)}` : source === "branch" ? "this branch" : "my uncommitted changes");
const placeOf = (step) => `${plainPath(step.path)}${step.line ? `, line ${step.line}` : ""}`;
const nameIn = (step) => (step.kind === "file" ? placeOf(step) : `${step.kind === "rest" ? "the code outside functions" : plainPath(step.name)} in ${placeOf(step)}`);

export function stepQuestion(step, source) {
  const users = step.used_by.slice(0, 3).map(([path, who]) => (who ? `${plainPath(who)} in ${plainPath(path)}` : plainPath(path)));
  const what = { new: "adds", changed: "changes", removed: "removes" }[step.change];
  return `Look at what ${changeName(source)} ${what}: ${nameIn(step)}. Say what can go wrong${users.length ? `, also for what uses it, such as ${users.join(", ")}` : ""}. Do not edit anything yet.`;
}

// The notes as one task. A pull request is not checked out, so nothing is edited for it.
export function notesTask(noted, source) {
  const end = source.startsWith("pr:") ? "Say for each note if it is right and how to fix it. Do not edit anything." : "Go through them one by one: say if the note is right, and fix it if it is.";
  return `I looked at ${changeName(source)} block by block. My notes:\n${noted.map(([step, note, isIn = true]) => `- ${nameIn(step)}${isIn ? "" : " (no longer in the change)"}: ${note}`).join("\n")}\n${end}`;
}

export function stepsNotes(data) {
  const out = [];
  if (data.unplaced.length) out.push(`Uses can be missing, because these could not be followed: ${data.unplaced.slice(0, 5).map(showHidden).join(", ")}${data.unplaced.length > 5 ? ", …" : ""}`);
  if (data.cut) out.push("There is more than was read or is shown.");
  out.push("Only Python is split into functions and followed, and some calls through objects are missed.");
  return out;
}

export const CUTTING = "Cutting the change into blocks…";

// town is the scene of the city, blockOf(path) the file in it or undefined. openFile(path, name) opens
// a file at a function, stopFile() drops one that is on its way. covered(), refresh() and report() are as
// for the folders.
export function createSteps({ stage, get, ask, town, blockOf, openFile, stopFile, covered, refresh, report }) {
  const $ = (id) => document.getElementById(id);
  let data = null;
  let at = -1; // the block that shows; data.steps.length: the end
  let opening = null; // whose changes are being read
  let asking = 0; // which reading is the latest
  let drawn = ""; // the block whose lines stand in the panel
  let place = 0; // how far down the list was when something else opened from it
  let seen = new Set(); // what the blocks held when they were looked at
  let notes = new Map(); // { source, step, text } by the change and the block

  const now = () => data?.steps[at];
  const isSeen = (step) => seen.has(contentOf(step));
  const noteKey = (step) => JSON.stringify([data.source, idOf(step)]);
  const noteOf = (step) => notes.get(noteKey(step))?.text || "";
  const noted = () => data.steps.filter(noteOf).map((step) => [step, noteOf(step), !step.isLeft]);
  const isOpenYet = (step) => !step.isLeft && !isSeen(step);
  const unseenFrom = (start) => {
    const order = data.steps.map((_, place) => (place + start) % data.steps.length);
    return order.find((place) => isOpenYet(data.steps[place])) ?? data.steps.length;
  };

  async function open(source) {
    const turn = (asking += 1);
    opening = source;
    if (data && data.source !== source) leave(); // these blocks are of another change
    if (!data && !covered()) $("map-sum").textContent = CUTTING;
    let found;
    try {
      found = await get(`steps?source=${encodeURIComponent(source)}`);
    } catch (error) {
      if (turn !== asking) return;
      opening = null;
      refresh();
      report(error);
      return;
    }
    if (turn !== asking) return;
    opening = null;
    const isFirst = !data;
    const before = now();
    data = found;
    // A block with a note stays in the list when it is gone from the change, and so does the one
    // whose note is being written.
    const known = new Set(data.steps.map(idOf));
    const kept = [...notes.values()].filter((note) => note.source === source).map((note) => note.step);
    if (before && document.activeElement === $("step-note")) kept.push(before);
    for (const step of kept) {
      if (known.has(idOf(step))) continue;
      known.add(idOf(step));
      data.steps.push({ ...step, isLeft: true });
    }
    const same = before ? data.steps.findIndex((step) => idOf(step) === idOf(before)) : -1;
    at = same >= 0 ? same : unseenFrom(0);
    refresh();
    if (isFirst && document.activeElement === $("map-canvas") && !$("map-step").hidden) $("step-next").focus();
  }

  // The files of the city: which blocks each one has, and who uses the block that shows.
  function onMap() {
    const files = new Map();
    for (const step of data?.steps || []) {
      if (step.isLeft) continue;
      const file = blockOf(step.path);
      if (file) files.set(file, [...(files.get(file) || []), step]);
    }
    const users = new Map();
    for (const use of now()?.used_by || []) {
      const file = blockOf(use[0]);
      if (file && file !== blockOf(now().path) && !users.has(file)) users.set(file, use);
    }
    return { files, users };
  }

  let marked = { files: new Map(), users: new Map() };
  const current = () => now() && blockOf(now().path);
  const scene = {
    get city() { return town.city; },
    get look() { return town.look; },
    set look(value) { town.look = value; },
    district: town.district,
    color(file) {
      if (file === current()) return CHANGED;
      if (marked.users.has(file)) return USES;
      return !marked.files.has(file) ? REST : marked.files.get(file).every(isSeen) ? SEEN : CHANGED;
    },
    outlined: (file) => file === current(),
    lit: (file) => marked.files.has(file) || marked.users.has(file),
    anyLit: () => marked.files.size > 0,
    lines(pen, over) {
      const to = current() && over(current());
      if (to) drawArcs(pen, USES, true, [...marked.users.keys()].map(over).filter(Boolean).map((from) => [from, to]));
    },
    names(pointed) {
      const some = [current(), scene.lit(pointed) ? pointed : null, ...[...marked.users.keys()].slice(0, NAMED)].filter(Boolean);
      return [...new Set(some)].map((file) => [file, file.path.split("/").pop(), file === current() ? "#ffb38f" : USES, 20]);
    },
    about(file) {
      const steps = marked.files.get(file);
      return [showHidden(file.path), ...(steps ? [`${count(steps.length, "block")}, ${steps.filter(isSeen).length} seen`] : []), ...(marked.users.has(file) ? [useText(marked.users.get(file))] : [])];
    },
    opens: (file) => scene.lit(file),
    pick(file) {
      const steps = marked.files.get(file);
      if (steps) go(data.steps.indexOf(steps.find((step) => !isSeen(step)) || steps[0]));
      else if (marked.users.has(file)) leaveFor(...marked.users.get(file));
    },
  };

  // Shows the list, the city and the block. The list is only built here, so that it keeps its place.
  function show() {
    stage().fresh();
    $("map-back").hidden = false;
    $("map-back").textContent = "← City";
    choices(false);
    $("map-canvas").setAttribute("aria-label", "The code as a city: the file of this block is outlined, and what uses it lights up. Arrow keys turn it, plus and minus zoom, Escape goes back.");
    $("map-ground").textContent = "Ground: lines";
    $("map-since").textContent = "Height: commits";
    legend("map-by-step");
    $("map-list-name").textContent = "Block by block";
    $("map-card").hidden = true;
    const box = $("map-files");
    const [top, title] = [box.children[0]?.isSteps ? box.scrollTop : place, box.contains(document.activeElement) ? document.activeElement.title : null];
    const rows = list();
    rows[0].isSteps = true; // the list that is there next time is this one
    box.replaceChildren(...rows);
    box.scrollTop = top;
    if (title !== null) (rows.map((row) => row.firstChild).find((button) => button?.title === title) || $("map-canvas")).focus({ preventScroll: true });
    panel();
  }

  function list() {
    const files = new Map();
    const left = [];
    data.steps.forEach((step, place) => {
      if (step.isLeft) left.push(rowOf(step, place));
      else files.set(step.path, [...(files.get(step.path) || []), rowOf(step, place)]);
    });
    const rows = [...[...files].flatMap(([path, some]) => section(showHidden(path), some)), ...section("Your notes on what is gone", left)];
    return [...(rows.length ? rows : [el("li", "muted", "Nothing changed here.")]), ...stepsNotes(data).map((text) => el("li", "muted", text))];
  }

  function rowOf(step, place) {
    const facts = stepFacts(step).join(". ");
    const mark = el("span", "seen", "");
    mark.setAttribute("role", "img");
    mark.hidden = true;
    const row = listRow({ name: stepLabel(step), title: `${stepLabel(step)} in ${showHidden(step.path)}. ${facts}`, more: [mark, ...counts(step)], why: facts, go: () => go(place), mark: (on) => stage().mark((on && blockOf(step.path)) || null) });
    Object.assign(row, { step, mark });
    return row;
  }

  function sum() {
    const listed = data.steps.filter((step) => !step.isLeft);
    $("map-sum").textContent = `${listed.filter(isSeen).length.toLocaleString("en")} of ${count(listed.length, "block")} seen.${data.cut || data.unplaced.length ? " Not everything was followed." : ""}`;
  }

  // The block that shows, and what was seen so far.
  function panel() {
    const [step, many] = [now(), noted().length];
    marked = onMap();
    sum();
    for (const row of $("map-files").children) {
      if (!row.step) continue;
      row.firstChild.setAttribute("aria-pressed", String(row.step === step));
      sign(row);
    }
    $("map-step").hidden = false;
    $("step-name").textContent = step ? `${at + 1}. ${stepLabel(step)}` : data.steps.length ? "That was all" : "Nothing changed here";
    $("step-facts").textContent = step ? `${showHidden(step.path)}${step.line ? `:${step.line}` : ""}. ${stepFacts(step).join(". ")}` : many ? `You wrote ${count(many, "note")}.` : "";
    const users = step ? step.used_by.slice(0, USERS) : [];
    const rest = step ? step.users + step.tests - users.length : 0;
    $("step-uses").replaceChildren(...users.map(userButton), ...(rest > 0 ? [el("span", "muted", `and ${rest.toLocaleString("en")} more`)] : []));
    const shows = step ? JSON.stringify([idOf(step), step.hunks]) : "";
    if (shows !== drawn) {
      $("step-diff").replaceChildren(...(step?.hunks.length ? [diffTable(step, false)] : []));
      $("step-diff").scrollTop = 0;
      drawn = shows;
    }
    $("step-diff").hidden = !step?.hunks.length;
    $("step-note").hidden = $("step-next").hidden = !step;
    $("step-ask").hidden = !step || Boolean(step.isLeft);
    if (step && $("step-note").value !== noteOf(step)) $("step-note").value = noteOf(step);
    $("step-inside").hidden = !step || step.isLeft || step.change === "removed" || !canOpen(step.path);
    $("step-back").disabled = at <= 0;
    hand(many);
    stage().draw();
  }

  // Marks a row of the list as seen, and as having a note.
  function sign(row) {
    const [has, was] = [noteOf(row.step), isSeen(row.step)];
    row.mark.hidden = !has && !was;
    row.mark.textContent = `${has ? "✎" : ""}${was ? "✓" : ""}`;
    row.mark.setAttribute("aria-label", [has ? "has a note" : "", was ? "seen" : ""].filter(Boolean).join(", "));
  }

  const rowNow = () => [...$("map-files").children].find((row) => row.step && row.step === now());

  function hand(many) {
    $("step-hand").hidden = !many;
    $("step-hand").textContent = `Hand over ${count(many, "note")}`;
  }

  function userButton(use) {
    const button = el("button", use[4] ? "link-button gone" : "link-button", useText(use));
    button.type = "button";
    button.addEventListener("click", () => leaveFor(...use));
    return button;
  }

  function leaveFor(path, who) {
    place = $("map-files").scrollTop;
    openFile(path, who);
    $("map-canvas").focus(); // the panel hides
  }

  function go(next) {
    stopFile(); // the last click counts
    at = next;
    panel();
    rowNow()?.scrollIntoView?.({ block: "nearest" });
  }

  function next() {
    const step = now();
    if (!step) return;
    seen.add(contentOf(step));
    go(unseenFrom(at + 1));
    if (!now()) ($("step-hand").hidden ? $("map-canvas") : $("step-hand")).focus(); // the button is gone
  }

  function write() {
    const step = now();
    if (!step) return;
    const text = $("step-note").value;
    stopFile(); // it would hide the field
    sum();
    if (text.trim()) notes.set(noteKey(step), { source: data.source, step, text });
    else notes.delete(noteKey(step));
    hand(noted().length);
    if (rowNow()) sign(rowNow());
  }

  function stop() {
    if (opening === null) return;
    asking += 1;
    opening = null;
  }

  // Nothing of the blocks shows any more.
  function leave() {
    data = null;
    at = -1;
    place = 0;
    drawn = "";
    $("map-step").hidden = true;
    if (!covered()) $("map-back").hidden = true; // else it leads out of the file
    refresh();
  }

  function close() {
    if (!data && opening === null) return;
    stop();
    leave();
  }

  return {
    start() {
      $("step-next").addEventListener("click", next);
      $("step-back").addEventListener("click", () => at > 0 && go(at - 1));
      $("step-hand").addEventListener("click", () => ask(notesTask(noted(), data.source)));
      $("step-ask").addEventListener("click", () => ask(stepQuestion(now(), data.source)));
      $("step-inside").addEventListener("click", () => leaveFor(now().path, now().kind === "file" ? null : now().name));
      $("step-note").addEventListener("input", write);
      $("step-note").addEventListener("keydown", (event) => {
        if (event.isComposing || !["Enter", "Escape"].includes(event.key)) return;
        event.preventDefault();
        event.stopPropagation(); // Escape only leaves the field
        if (event.key === "Enter") next();
        else $("step-next").focus();
      });
    },
    open,
    show,
    isOpen: () => Boolean(data),
    isBusy: () => Boolean(data || opening !== null),
    scene: () => (data && town.city ? scene : null),
    stop,
    // Other changes are chosen, or the same were read again. "" for none.
    again(source) {
      if (!data && opening === null) return;
      if (source) open(source);
      else close();
    },
    close,
    // Another project: nothing of the last one stays.
    forget() {
      [seen, notes] = [new Set(), new Map()];
      close();
    },
  };
}
