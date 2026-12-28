// The Map view: the project's code as a city that can be turned. The files to look at first stand
// beside it. File names can come from strangers, so they go in as text, hidden characters visible.

import { COLORS, MAX_BLOCKS, colorOf, firstLook, hottest, plan } from "./city.js";
import { caveats, changesSummary, drawArcs, litBy, plainPath, reasons, sorted, useQuestion, usesSummary } from "./impact.js";
import { el, showHidden } from "./render.js";
import { counts, sourceMenu } from "./review.js";
import { REST, createStage } from "./stage.js";

const LISTED = 40;
const PICKED = "#f3c969";
const CHANGED = "#eb6834";
const USES = "#f3c969"; // uses what changed
const FAR = "#8a7440"; // uses those
const CHOSEN = "#e8ebf1"; // the picked file while changes are lit, when the other colors are taken
const MAX_ARCS = 120;
const NAMED = 6; // changed files with a name in the city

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
  let picked = null;
  let reading = 0; // which reading is the latest
  let loading = false;
  const town = {
    city: null, // where each file stands
    look: firstLook(),
    district: "/",
    color: colorFor,
    outlined: (file) => file === picked && Boolean(changed),
    lit: (file) => lit.has(file) || used.has(file),
    anyLit: () => lit.size + used.size > 0,
    lines,
    names,
    about,
    opens: (file) => lit.has(file),
    pick: (file) => (lit.has(file) ? open(source, changed, lit.get(file)) : pick(file)),
    back: () => false,
  };
  const stage = createStage({ scene: () => (town.city ? town : null) });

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
      town.city = files.length ? plan(files, found.name) : null;
      if (!picked?.outside) picked = files.find((file) => file.path === picked?.path) || null;
      stage.fresh();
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
    const drawn = town.city ? town.city.blocks.map((block) => block.file) : [];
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
    files = town.city = picked = null;
    stage.fresh();
    $("map-sum").textContent = "";
    $("map-files").replaceChildren();
    $("map-card").hidden = true;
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
    for (const type of ["pointerenter", "focus"]) show.addEventListener(type, () => stage.mark(file || null));
    for (const type of ["pointerleave", "blur"]) show.addEventListener(type, () => stage.mark(null));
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
    stage.draw();
  }

  function colorFor(file) {
    if (!changed) return file === picked ? PICKED : colorOf(file.complexity);
    if (lit.has(file)) return CHANGED;
    if (used.has(file)) return USES;
    return file === picked ? CHOSEN : far.has(file) ? FAR : REST;
  }

  // Lines from the files that use changed code to it. One that is chosen or pointed at stands out.
  function lines(pen, over, pointed) {
    if (!used.size) return;
    const place = new Map([...lit].map(([file, index]) => [changed.files[index].path, file]));
    for (const [file, index] of lit) if (changed.files[index].old_path) place.set(changed.files[index].old_path, file);
    const all = [...used].flatMap(([file, use]) => [...new Set(use.calls.map((call) => place.get(call[2])))].filter(Boolean).map((to) => [file, to]));
    const own = all.filter(([file, to]) => [file, to].includes(pointed) || file === picked);
    const shown = own.length ? own : all.slice(0, MAX_ARCS);
    drawArcs(pen, USES, own.length > 0, shown.map(([from, to]) => [over(from), over(to)]));
  }

  // The files with a name over them: [file, name, color, how far above], the most telling first.
  function names(pointed) {
    const size = ([, at]) => changed.files[at].added + changed.files[at].removed;
    const first = changed
      ? [...lit].sort((a, b) => size(b) - size(a)).slice(0, NAMED).map(([file]) => file)
      : hottest(files).slice(0, 3).filter((file) => file.commits);
    const named = [pointed && town.lit(pointed) ? pointed : null, picked, ...first, ...[...used].filter(([, use]) => !use.test).slice(0, NAMED).map(([file]) => file)].filter(Boolean);
    // A changed block can be small, so its name stands above it and not on it.
    return [...new Set(named)].map((file) => [file, file.path.split("/").pop(), lit.has(file) ? "#ffb38f" : used.has(file) || !changed ? PICKED : CHOSEN, changed ? 20 : 0]);
  }

  // What stands beside the pointer.
  function about(file) {
    const change = changed?.files[lit.get(file)];
    const more = change ? [`+${change.added} −${change.removed}. Click for the diff.`] : used.has(file) ? reasons(used.get(file)) : far.has(file) ? ["Uses a file that uses what changed."] : [];
    return [showHidden(file.path), facts(file), ...more];
  }

  // Another project: nothing of the last one stays.
  function enter(root) {
    if (root && project && root !== project) {
      asking += 1;
      light("", null);
      forget();
      town.look = firstLook();
      loading = false; // the next reading makes an answer about the other project too late
    }
    if (root) project = root;
  }

  return {
    start() {
      stage.start();
      $("map-source").addEventListener("click", () => {
        const none = { value: "", label: "No changes", detail: "Color shows the complexity.", current: !wanted };
        sourceMenu({ button: $("map-source"), title: "Which changes light up", current: wanted, first: [none], get, choose: readChanges, report });
      });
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
      else stage.draw();
    },
  };
}
