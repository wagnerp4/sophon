// The folders of the project in the Map view: which ones use which. What is built on the others
// stands at the back, what they stand on in front. The ground is the files, the height how often
// others use it. Names can come from strangers, so they go in as text, hidden characters visible.

import { COLORS, firstLook } from "./city.js";
import { drawArcs, plainPath } from "./impact.js";
import { listRow, section } from "./inside.js";
import { el, showHidden } from "./render.js";
import { CHANGED, PICKED, legend } from "./stage.js";

export const AGAINST = "#f3c969"; // a use against the way of the others
export const NEW = "#ff5d5d"; // one that the change brings
const PLAIN = "#8c97a8";
const LISTED = 40;
const HALF = 50; // the ground reaches from -50 to 50, like that of the city
const TALLEST = 22;
const MAX_ARCS = 200;
const GAP = 0.8; // between layers, in rows, when a layer takes several of those
const ROOMY = 0.08; // of the ground, for a block and what is around it

const count = (value, word) => `${value.toLocaleString("en")} ${word}${value === 1 ? "" : "s"}`;
const join = (folder, name) => [folder, name].filter(Boolean).join("/");
const nameOf = (path) => showHidden(path.split("/").pop()) || "the project";

export const unitLabel = (name, folder) => (name ? showHidden(name) : `Files in ${nameOf(folder)}`);
export const arrowLabel = ({ user, used, folder }) => `${unitLabel(user, folder)} → ${unitLabel(used, folder)}`;

export function arrowFacts(arrow) {
  return [
    count(arrow.count, "use"),
    ...(arrow.against ? ["Against the way of the other uses: it closes a circle"] : []),
    ...(arrow.new ? ["New in this change"] : []),
  ];
}

export function unitFacts(unit, arrows) {
  const [uses, users] = [arrows.filter((at) => at.user === unit.name).length, arrows.filter((at) => at.used === unit.name).length];
  return [
    count(unit.files, "file"),
    ...(unit.changed ? [`${unit.changed.toLocaleString("en")} changed`] : []),
    `Uses ${uses.toLocaleString("en")} beside it, ${users.toLocaleString("en")} ${users === 1 ? "uses" : "use"} it`,
  ];
}

export function foldersSummary(data) {
  const against = data.arrows.filter((at) => at.against).length;
  const out = [`${showHidden(data.path) || "The project"}: ${count(data.units.length, "folder")}, ${count(data.arrows.length, "link")} between them, ${against.toLocaleString("en")} against the others.`];
  if (data.new_against.length) out.push(`The change adds ${data.new_against.length.toLocaleString("en")} against the others.`);
  else if (data.compared) out.push("The change adds none against the others.");
  if (data.cut || data.unplaced.length) out.push("Not everything was followed.");
  return out.join(" ");
}

export function foldersNotes(data, source) {
  const out = [];
  if (source && !data.compared) out.push("Not all code could be read, so uses that are new are not named.");
  if (data.unplaced.length) out.push(`Uses can be missing, because these could not be followed: ${data.unplaced.slice(0, 5).map(showHidden).join(", ")}${data.unplaced.length > 5 ? ", …" : ""}`);
  if (data.cut) out.push("There is more than was read or is shown.");
  out.push("Only Python is followed, without tests and without uses that are not sure.");
  return out;
}

export function arrowPlace(arrow) {
  const [user, who, used, what] = arrow.places[0];
  return `for example ${who ? `${showHidden(who)} in ` : ""}${plainPath(user)} uses ${showHidden(what)} of ${plainPath(used)}`;
}

export function arrowQuestion(arrow, source) {
  const name = (unit) => (unit ? plainPath(join(arrow.folder, unit)) : `the files directly in ${plainPath(arrow.folder) || "the project folder"}`);
  const change = source.startsWith("pr:") ? `Pull request #${source.slice(3)} makes` : source === "branch" ? "This branch makes" : "My uncommitted change makes";
  const start = arrow.new ? `${change} ${name(arrow.user)} use ${name(arrow.used)}` : `${name(arrow.user)} uses ${name(arrow.used)}`;
  const ask = arrow.against ? "This closes a circle between folders. Say whether that is a problem here and what the smallest fix would be." : "Say what this use is for and whether it belongs there.";
  return `${start}, ${arrowPlace(arrow)}. ${ask}`;
}

export function unitQuestion(unit, folder) {
  const what = unit.name ? `the folder ${plainPath(join(folder, unit.name))}` : `the files directly in ${plainPath(folder) || "the project folder"}`;
  return `Look at ${what} and explain what it is for, what it should not depend on, and whether it does.`;
}

// A layer takes several rows only when its blocks would be too small to click otherwise.
function wrapped(layers) {
  const longest = Math.max(1, ...layers.map((layer) => layer.length));
  const deep = (most) => layers.reduce((sum, layer) => sum + Math.ceil(layer.length / most), most < longest ? GAP * (layers.length - 1) : 0);
  const roomFor = (most) => Math.min(1 / deep(most), 0.8 / most);
  let best = longest;
  if (roomFor(longest) < ROOMY) for (let most = longest - 1; most > 0; most -= 1) if (roomFor(most) > roomFor(best)) best = most;
  return layers.map((layer) => Array.from({ length: Math.ceil(layer.length / best) }, (_, at) => layer.slice(at * best, (at + 1) * best)));
}

// The city of the folders: the top layer at the back, the lowest in front. Rows and what stands in
// them are nested as in city.js, so that the farthest can be drawn first from any side.
export function rows(units, arrows) {
  const layers = wrapped([...new Set(units.map((unit) => unit.layer))].sort((a, b) => a - b).map((layer) => units.filter((unit) => unit.layer === layer)));
  const lines = layers.flat();
  const gap = lines.length > layers.length ? GAP : 0; // else the rows of one layer would look like layers
  const places = layers.flatMap((layer, at) => layer.map(() => at * gap)).map((above, line) => above + line + 0.5);
  const used = new Map(units.map((unit) => [unit, arrows.reduce((sum, at) => sum + (at.used === unit.name ? at.count : 0), 0)]));
  const [most, largest] = [Math.max(1, ...used.values()), Math.max(1, ...units.map((unit) => unit.files))];
  const deep = (2 * HALF) / Math.max(1, lines.length + gap * (layers.length - 1));
  const widest = (2 * HALF * 0.8) / Math.max(1, ...lines.map((row) => row.length));
  const room = Math.min(deep, widest, 30) * 0.75;
  const blocks = [];
  const nest = (parts, across) => parts.reduceRight((two, one) => (two ? { across, one, two } : one), null);
  const inside = nest(lines.map((row, line) => nest(row.map((unit, at) => {
    const side = room * Math.max(0.2, Math.sqrt(unit.files / largest));
    const aside = line % 2 ? 0.7 : 0.3; // else rows of one would stand behind each other
    const [x, y] = [-HALF + ((at + aside) * 2 * HALF) / row.length, -HALF + places[line] * deep];
    const block = { file: unit, x: x - side / 2, y: y - side / 2, w: side, h: side, tall: 1 + (TALLEST * used.get(unit)) / most };
    blocks.push(block);
    return { block };
  }), true)), false);
  const ground = { x: -HALF, y: -HALF, w: 2 * HALF, h: 2 * HALF, name: "", depth: 0 };
  return { root: { ground, inside }, blocks, grounds: [ground] };
}

// stage() is the drawing, get and ask are the map's, openFile(path, name) shows a file from the inside,
// covered() says if a file lies over the folders: then nothing here touches the page. refresh() shows
// what is on top now, report(error) shows an error, stopFile() drops a file still on its way,
// current() is whose changes are chosen now, and home() names where closing leads.
export function createFolders({ stage, get, ask, openFile, covered, stopFile, refresh, report, current, home }) {
  const $ = (id) => document.getElementById(id);
  let shown = null; // { data, source, scene }
  let picked = null; // a unit or an arrow
  let first = ""; // the folder that opened first: from there, back leads out of the folders
  let asking = 0; // which reading is the latest
  let opening = null; // what is being read

  // Reads a folder and shows it, null for the one to start with. choose(data) gives what to pick in it.
  async function open(path, source, choose = () => null) {
    const turn = (asking += 1);
    opening = { path, choose };
    $("map-sum").textContent = "Looking at the folders…";
    let data;
    try {
      data = await get(`folders?source=${encodeURIComponent(source)}${path === null ? "" : `&path=${encodeURIComponent(path || ".")}`}`);
    } catch (error) {
      if (turn !== asking) return;
      opening = null;
      if (shown && shown.source === source) refresh();
      else close();
      report(error);
      return;
    }
    if (turn !== asking) return;
    opening = null;
    const before = shown?.data.path === data.path ? shown : null;
    if (path === null || !shown) first = data.path;
    shown = { data, source, scene: sceneOf(data) };
    if (before) shown.scene.look = before.scene.look;
    const last = picked;
    picked = choose(data) || null;
    if (covered()) refresh();
    else show(Boolean(before) && isSame(last, picked));
  }

  // Opens a folder that was asked for. The last click counts, not a file that is still being read.
  function visit(path, choose) {
    stopFile();
    return open(path, current(), choose);
  }

  const isSame = (one, two) => one === two || Boolean(one && two && one.name === two.name && one.user === two.user && one.used === two.used);

  function sceneOf(data) {
    const units = new Map(data.units.map((unit) => [unit.name, unit]));
    const ends = (arrow) => [units.get(arrow.user), units.get(arrow.used)];
    const touches = (arrow, unit) => ends(arrow).includes(unit);
    const colorOf = (arrow) => (!arrow.against ? PLAIN : arrow.new ? NEW : AGAINST);
    return {
      city: rows(data.units, data.arrows),
      look: { ...firstLook(), yaw: 0.35 },
      district: "",
      color: (unit) => (unit === picked || (picked?.used !== undefined && touches(picked, unit)) ? PICKED : unit.changed ? CHANGED : COLORS[3]),
      outlined: (unit) => unit === picked,
      lit: () => false,
      anyLit: () => false,
      lines(pen, over, pointed) {
        const chosen = pointed || picked;
        const own = !chosen ? [] : chosen.used !== undefined ? [chosen] : data.arrows.filter((arrow) => touches(arrow, chosen));
        // The loud ones last, so that nothing covers them.
        const order = [PLAIN, AGAINST, NEW];
        for (const color of order) {
          const some = (own.length ? own : data.arrows).filter((arrow) => colorOf(arrow) === color).slice(0, MAX_ARCS);
          drawArcs(pen, color, own.length > 0 || color !== PLAIN, some.map((arrow) => ends(arrow).map(over)));
        }
      },
      names: (pointed) => [...new Set([pointed, ...(picked?.used === undefined ? [picked] : ends(picked)), ...data.units].filter(Boolean))].map((unit) => [unit, unitLabel(unit.name, data.path), PICKED, 14]),
      about: (unit) => [unitLabel(unit.name, data.path), ...unitFacts(unit, data.arrows)],
      opens: () => true,
      pick,
    };
  }

  // keep: the list is the one that showed before, read again.
  function show(keep = false) {
    const { data, source } = shown;
    stage().fresh();
    $("map-back").hidden = false;
    $("map-back").textContent = backText();
    $("map-folders").hidden = $("map-improve").hidden = true;
    $("map-canvas").setAttribute("aria-label", "The folders: every block is a folder, and lines run to what it uses. Arrow keys turn it, plus and minus zoom, Escape goes back.");
    $("map-ground").textContent = "Ground: files";
    $("map-since").textContent = "Height: how often others use it";
    legend("map-by-folder");
    $("map-sum").textContent = foldersSummary(data);
    fill(data, source, keep);
  }

  function fill(data, source, keep = false) {
    $("map-list-name").textContent = !picked ? "Folders" : picked.used === undefined ? unitLabel(picked.name, data.path) : arrowLabel(picked);
    const box = $("map-files");
    const [top, focused] = [keep ? box.scrollTop : 0, box.contains(document.activeElement) ? document.activeElement : null];
    box.replaceChildren(...(!picked ? overview(data, source) : [all(), ...(picked.used === undefined ? around(picked, data) : places(picked))]));
    box.scrollTop = top;
    const again = keep && focused && [...box.children].map((row) => row.firstChild).find((button) => button?.title && button.title === focused.title);
    if (focused) (again || box.querySelector("button") || $("map-canvas")).focus({ preventScroll: true });
    $("map-card").hidden = !picked;
    if (picked) {
      const isUnit = picked.used === undefined;
      $("map-card-name").textContent = isUnit ? unitLabel(picked.name, data.path) : arrowLabel(picked);
      $("map-card-facts").replaceChildren(...(isUnit ? unitFacts(picked, data.arrows) : arrowFacts(picked)).map((text) => el("span", "", text)));
      $("map-inside").textContent = "Open this folder";
      $("map-inside").hidden = !(isUnit && picked.inner);
      $("map-diff").hidden = true;
      $("map-ask").textContent = isUnit ? "Ask about this folder" : "Ask about this use";
    }
    stage().draw();
  }

  const all = () => listRow({ name: "← All folders", title: "All folders", go: () => pick(null) });

  function arrowRow(arrow) {
    const here = arrow.folder === shown.data.path;
    const why = [count(arrow.count, "use"), ...(here ? [] : [`in ${showHidden(arrow.folder) || "the project"}`])].join(", ");
    const same = (at) => at.user === arrow.user && at.used === arrow.used;
    const go = () => (here ? pick(shown.data.arrows.find(same) || null) : visit(arrow.folder, (data) => data.arrows.find(same)));
    return listRow({ name: arrowLabel(arrow), title: [arrowLabel(arrow), ...arrowFacts(arrow)].join(". "), why, go });
  }

  const arrowList = (title, arrows) => section(title, arrows.slice(0, LISTED).map(arrowRow), arrows.length);

  function overview(data, source) {
    const units = data.units.map((unit) => {
      const name = unitLabel(unit.name, data.path);
      return listRow({ name, title: [name, ...unitFacts(unit, data.arrows)].join(". "), why: unitFacts(unit, data.arrows).join(". "), go: () => pick(unit), mark: (on) => stage().mark(on ? unit : null) });
    });
    return [
      ...arrowList("New, and against the others", data.new_against),
      ...arrowList("Against the others", data.arrows.filter((at) => at.against && !at.new)),
      ...arrowList("New", data.arrows.filter((at) => at.new && !at.against)),
      ...section("From the top down", units),
      ...foldersNotes(data, source).map((text) => el("li", "muted", text)),
    ];
  }

  function around(unit, data) {
    return [...arrowList("Uses", data.arrows.filter((at) => at.user === unit.name)), ...arrowList("Used by", data.arrows.filter((at) => at.used === unit.name))];
  }

  function places(arrow) {
    const found = arrow.places.map(([user, who, used, what]) => {
      const name = `${showHidden(who) || "The file"} uses ${showHidden(what)}`;
      const why = `${showHidden(user)} → ${showHidden(used)}`;
      return listRow({ name, title: `${name}: ${why}`, why, go: () => openFile(user, who) });
    });
    const more = arrow.count - arrow.places.length;
    return [...section("Where", found, arrow.count), ...(more > 0 ? [el("li", "muted", `and ${more.toLocaleString("en")} more`)] : [])];
  }

  function pick(what) {
    picked = what;
    fill(shown.data, shown.source);
  }

  const above = (path) => path.split("/").slice(0, -1).join("/");
  const isTop = () => !shown || shown.data.path === first || !`${shown.data.path}/`.startsWith(first ? `${first}/` : "");
  const backText = () => (isTop() ? home() : `← ${nameOf(above(shown.data.path))}`);

  function back() {
    if (!shown || isTop()) return close();
    const { path } = shown.data;
    visit(above(path), (data) => data.units.find((unit) => unit.name === path.split("/").pop()));
  }

  function close() {
    asking += 1;
    shown = picked = opening = null;
    if (!covered()) {
      stage().fresh();
      $("map-by-folder").hidden = $("map-back").hidden = true;
    }
    refresh();
  }

  return {
    open(source) {
      stopFile();
      open(null, source);
    },
    // Opens the folder of a use and chooses that.
    openUse: (use, source) => open(use.folder, source, (data) => data.arrows.find((at) => isSame(at, use))),
    // Drops the folders that are on their way while none show yet.
    stop() {
      if (shown || !opening) return;
      asking += 1;
      opening = null;
    },
    show,
    back,
    close,
    isOpen: () => Boolean(shown),
    isBusy: () => Boolean(shown || opening),
    scene: () => shown?.scene || null,
    // Goes into the chosen folder.
    enter: () => picked?.inner && visit(join(shown.data.path, picked.name)),
    // Reads the open folder again, with other changes.
    again(source) {
      // What is chosen when the answer comes, not now.
      const same = (data) => picked && (picked.used === undefined ? data.units : data.arrows).find((at) => isSame(at, picked));
      if (opening) open(opening.path, source, opening.choose);
      else if (shown) open(shown.data.path, source, same);
    },
    ask: () => picked && ask(picked.used === undefined ? unitQuestion(picked, shown.data.path) : arrowQuestion(picked, shown.source)),
  };
}
