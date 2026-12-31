// The Map view: the project's code as a city that can be turned. The files to look at first stand
// beside it. File names can come from strangers, so they go in as text, hidden characters visible.

import { COLORS, MAX_BLOCKS, colorOf, firstLook, hottest, plan } from "./city.js";
import { createFolders } from "./folders.js";
import { caveats, changesSummary, drawArcs, litBy, plainPath, reasons, sorted, useQuestion, usesSummary } from "./impact.js";
import { createImprove } from "./improve.js";
import { canOpen, createInside, listRow, section } from "./inside.js";
import { el, showHidden } from "./render.js";
import { counts, sourceMenu } from "./review.js";
import { CHANGED, CHOSEN, PICKED, REST, USES, choices, createStage, legend } from "./stage.js";
import { CUTTING, createSteps } from "./steps.js";
import { createWork } from "./work.js";

const LISTED = 40;
const NO_CODE = "There are no code files here.";
const FAR = "#8a7440"; // uses those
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
// open(source, data, at) shows the diff of a changed file, report(error) shows an error, chat() is what
// the open chat did so far.
export function createMap({ get, ask, open, report, chat }) {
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
  };
  const home = () => (improve.isOpen() ? "← Improve" : work.isOpen() ? "← Sophon at work" : steps.isOpen() ? "← Steps" : "← City"); // what lies under the folders and files
  const isCovered = () => inside.isOpen() || folders.isOpen();
  const stage = createStage({ scene: () => inside.scene() || folders.scene() || improve.scene() || work.scene() || steps.scene() || (town.city ? town : null) });
  const inside = createInside({ stage: () => stage, get, ask, diffOf: diffFor, back: () => (folders.isOpen() ? "← Folders" : home()), current: () => source, closed: atHome, report });
  const folders = createFolders({ stage: () => stage, get, ask, openFile: (path, name) => inside.open(path, source, name), covered: () => inside.isOpen(), stopFile: () => inside.stop(), refresh: () => (inside.isOpen() ? inside.rename() : atHome()), report, current: () => source, home });
  const improve = createImprove({ stage: () => stage, get, ask, town, blockOf: (path) => place.get(path), openFile: (path, name) => inside.open(path, source, name), openFolders: (use) => folders.openUse(use), refresh: () => (isCovered() ? inside.rename() : atHome()), report });
  const steps = createSteps({ stage: () => stage, get, ask, town, blockOf, openFile: (path, name) => inside.open(path, source, name), stopFile: () => inside.stop(), covered: isCovered, refresh: () => (isCovered() ? inside.rename() : atHome()), report });
  const work = createWork({ stage: () => stage, town, chat, openFile: (path) => inside.open(folder ? `${folder}/${path}` : path, source), covered: () => isCovered() || !files || !files.length, refresh: () => (isCovered() ? inside.rename() : atHome()) });
  let since = "";
  let place = new Map(); // path from the top of the checkout -> file in the city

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
      say(files.length ? "" : NO_CODE);
      since = found.since;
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
    seekUses();
    if (files) relight();
    steps.again(changed?.files.length ? source : "");
    folders.again(source);
    inside.again(source);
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
    place = new Map(drawn.map((file) => [(folder ? `${folder}/` : "") + file.path, file]));
    const uses = impact && !impact.error ? impact : { uses: [], far: [] };
    used = new Map(uses.uses.map((use) => [place.get(use.path), use]).filter(([file]) => file && !lit.has(file)));
    far = new Set(uses.far.map((path) => place.get(path)).filter(Boolean));
    if (picked?.outside) picked = place.get(picked.path) || (useOf(picked) ? picked : null);
    if (inside.isBusy() || folders.isOpen()) stage.draw(); // those read their own part again
    else atHome();
  }

  // Shows the city, or the folders or what to improve when they are open, not the inside of a file.
  function atHome() {
    if (!files) return;
    if (folders.isOpen()) return folders.show();
    if (improve.isOpen()) return improve.show();
    if (work.isOpen()) return work.show();
    if (steps.isOpen()) {
      say(""); // the blocks need no city
      return steps.show();
    }
    if (!files.length) say(NO_CODE);
    choices(true);
    $("map-steps").hidden = !changed?.files.length;
    $("map-canvas").setAttribute("aria-label", "The code as a city: every block is a file. Arrow keys turn it, plus and minus zoom.");
    $("map-ground").textContent = "Ground: lines";
    $("map-inside").textContent = "Look inside";
    legend(changed ? "map-by-change" : "map-by-color");
    $("map-since").textContent = `Height: commits since ${showHidden(since)}`;
    $("map-sum").textContent = steps.isBusy() ? CUTTING : !files.length ? "" : changed ? `${changesSummary(changed, lit)}${changed.files.length ? ` ${usesSummary(impact, changedPaths())}` : ""}` : mapSummary(files, cut);
    list();
    pick(picked);
  }

  // The file in the city for a path from the top of the checkout. A changed one can have another name here.
  function blockOf(path) {
    return place.get(path) || [...lit].find(([, at]) => changed.files[at].path === path)?.[0];
  }

  // What opens the diff of a file, by its path from the top of the checkout. null: it did not change.
  function diffFor(path) {
    const at = changed ? changed.files.findIndex((file) => file.path === path || file.old_path === path) : -1;
    return at < 0 ? null : () => open(source, changed, at);
  }

  const fullPath = (file) => (file.outside || !folder ? file.path : `${folder}/${file.path}`);

  // How a file uses changed code. One outside the city is known by its path in the checkout only.
  function useOf(file) {
    return file?.outside ? impact?.uses?.find((use) => use.path === file.path) : used.get(file);
  }

  function forget() {
    files = town.city = picked = null;
    place = new Map();
    improve.close();
    work.close();
    steps.close();
    folders.close();
    inside.close();
    $("map-sum").textContent = "";
    $("map-files").replaceChildren();
    $("map-card").hidden = true;
  }

  function say(text) {
    $("map-note").textContent = text;
    $("map-note").hidden = !text;
    $("map-body").hidden = Boolean(text);
    $("map-above").disabled = $("map-in").disabled = $("map-out").disabled = $("map-source").disabled = $("map-folders").disabled = $("map-improve").disabled = $("map-work").disabled = $("map-steps").disabled = Boolean(text);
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
    const [top, title] = [listed === source && box.children[0]?.isCity ? box.scrollTop : 0, box.contains(document.activeElement) ? document.activeElement.title : null];
    if (rows[0]) rows[0].isCity = true; // else the list of another view was there
    box.replaceChildren(...rows);
    box.scrollTop = top;
    listed = source;
    if (title !== null) rows.flatMap((row) => [...row.children]).find((button) => button.title === title)?.focus({ preventScroll: true });
  }

  function listChanges() {
    const place = new Map([...lit].map(([file, at]) => [at, file]));
    const rows = changed.files.map((change, at) => {
      const row = fileRow(change.path, place.get(at), counts(change), "", () => open(source, changed, at));
      if (canOpen(change.path) && change.status !== "deleted") row.appendChild(insideButton(change.path));
      return row;
    });
    fillList(rows.length ? [...rows, ...listUses()] : [el("li", "muted", "Nothing changed here.")]);
  }

  function fileRow(path, file, more, why, go) {
    const title = `${showHidden(path)}${file ? "" : " (not in the city)"}${why ? `: ${why}` : ""}`;
    return listRow({ name: showHidden(path), title, more, why, muted: !file, go, mark: (on) => stage.mark((on && file) || null) });
  }

  // Choosing a changed file opens its diff, so its inside has a button of its own.
  function insideButton(path) {
    const button = el("button", "inside", "Inside");
    button.type = "button";
    button.title = `Look inside ${showHidden(path)}`;
    button.addEventListener("click", () => inside.open(path, source));
    return button;
  }

  function listUses() {
    if (!impact) return [el("li", "muted", "Looking for what uses it…")];
    const notes = caveats(impact).map((text) => el("li", "muted", text));
    if (impact.error) return notes;
    const { code, tests, inside: own } = sorted(impact, changedPaths());
    const block = new Map([...used].map(([file, use]) => [use, file]));
    const diffOf = (path) => changed.files.findIndex((file) => file.path === path || file.old_path === path);
    const using = (use) => fileRow(use.path, block.get(use), [], reasons(use).join("; "), () => pick(block.get(use) || { path: use.path, outside: true }));
    const toDiff = (path, why) => {
      const at = diffOf(path);
      return fileRow(path, [...lit].find(([, place]) => place === at)?.[0], [], why, () => open(source, changed, at));
    };
    return [
      ...section("Uses what changed", code.map(using)),
      ...section("Tests that use it", tests.map(using)),
      ...section("Unchanged code in changed files", own.map((use) => toDiff(use.path, reasons(use).join("; ")))),
      ...section("Changed, and no test found", impact.untested.filter(([path]) => diffOf(path) >= 0).map(([path, name]) => toDiff(path, showHidden(name)))),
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
      $("map-inside").hidden = !canOpen(file.path);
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
      steps.forget();
      folders.close(); // else what is open is asked of the other project
      inside.close();
      light("", null);
      forget();
      town.look = firstLook();
      loading = false; // the next reading makes an answer about the other project too late
    }
    if (root) project = root;
  }

  // From what shows to what lies under it.
  function goBack() {
    if (inside.isBusy()) inside.close();
    else if (folders.isBusy()) folders.back();
    else if (improve.isBusy()) improve.close();
    else if (work.isOpen()) work.close();
    else steps.close();
    $("map-canvas").focus();
  }

  // The last click counts, so what is on its way does not open any more.
  function goStepwise() {
    for (const view of [inside, folders, improve]) view.stop();
    steps.open(source);
  }

  return {
    start() {
      stage.start();
      steps.start();
      $("map-steps").addEventListener("click", () => {
        goStepwise();
        $("map-canvas").focus(); // this button hides
      });
      $("map-source").addEventListener("click", () => {
        const none = { value: "", label: "No changes", detail: "Color shows the complexity.", current: !wanted };
        sourceMenu({ button: $("map-source"), title: "Which changes light up", current: wanted, first: [none], get, choose: readChanges, report });
      });
      $("map-reload").addEventListener("click", () => {
        load();
        improve.again();
        if (wanted) readChanges(wanted);
        else {
          folders.again(source);
          inside.again(source);
        }
      });
      $("map-back").addEventListener("click", goBack);
      $("map-improve").addEventListener("click", () => {
        inside.stop(); // the last click counts
        folders.stop();
        steps.stop();
        improve.open();
        $("map-canvas").focus(); // this button hides
      });
      $("map-work").addEventListener("click", () => {
        for (const view of [inside, folders, improve, steps]) view.stop(); // the last click counts
        work.open();
        $("map-canvas").focus(); // this button hides
      });
      $("map-folders").addEventListener("click", () => {
        improve.stop();
        steps.stop();
        folders.open(source);
        $("map-canvas").focus(); // this button hides
      });
      $("map-inside").addEventListener("click", () => {
        if (folders.isOpen()) folders.enter();
        else if (improve.isOpen()) improve.enter();
        else if (work.isOpen()) work.enter();
        else if (picked) inside.open(fullPath(picked), source);
        $("map-canvas").focus(); // this button hides
      });
      $("map-diff").addEventListener("click", () => inside.diff());
      $("map-ask").addEventListener("click", () => {
        if (inside.isOpen()) return inside.ask();
        if (folders.isOpen()) return folders.ask();
        if (improve.isOpen()) return improve.ask();
        if (work.isOpen()) return work.picked() && ask(question(work.picked()));
        const use = useOf(picked);
        if (picked) ask(use ? useQuestion(use, source) : question(picked.path));
      });
      $("map-ramp").replaceChildren(...COLORS.map((color) => {
        const step = el("span");
        step.style.background = color;
        return step;
      }));
    },
    // Escape: goes back towards the city. False when that is what shows.
    leave() {
      if (!work.isOpen() && ![inside, folders, improve, steps].some((view) => view.isBusy())) return false;
      goBack();
      return true;
    },
    // Lights up changes that were read already, for the next time the view opens. stepwise: they
    // open block by block.
    give(root, next, data, stepwise = false) {
      enter(root);
      // The changed files are what was asked for.
      improve.close();
      work.close();
      steps.close();
      if (folders.isBusy()) folders.close();
      if (inside.isBusy()) inside.close();
      asking += 1;
      given = true;
      light(next, data);
      if (stepwise) goStepwise();
    },
    // The open chat went on, or another one is open now.
    follow: () => work.follow(),
    isFollowing: () => work.isOpen(),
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
