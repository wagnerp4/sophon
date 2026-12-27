// The Review view: what changed in the project or in a pull request, next to each other or in one
// column, and the button that asks the model to review it. Diffs can come from strangers, so all
// of their text goes in as text, with hidden characters made visible.

import { closeMenu, openMenu } from "./controls.js";
import { el, showHidden } from "./render.js";

const LONG_FILE = 800; // lines; a longer file opens on a click
const PULLS = "pulls";
const LOCAL = [
  { value: "changes", label: "Uncommitted changes", detail: "What you and Sophon changed since the last commit." },
  { value: "branch", label: "This branch", detail: "Everything this branch adds to the main branch." },
];

export function sourceRows(current) {
  return [
    ...LOCAL.map((row) => ({ ...row, current: row.value === current })),
    { value: PULLS, label: "Pull requests on GitHub", detail: "Asks GitHub which ones are open.", current: false },
  ];
}

export function pullRows(pulls, current) {
  return pulls.map((pull) => ({
    value: `pr:${pull.number}`,
    label: `#${pull.number} ${showHidden(pull.title)}`,
    detail: `${showHidden(pull.author)}, into ${showHidden(pull.base)}${pull.draft ? " · draft" : ""}`,
    current: current === `pr:${pull.number}`,
  }));
}

// Pairs the removed lines of a block with the added ones after them: [left, right], null for none.
export function sideBySide(lines) {
  const rows = [];
  let removed = [];
  let added = [];
  const flush = () => {
    for (let at = 0; at < Math.max(removed.length, added.length); at += 1) rows.push([removed[at] || null, added[at] || null]);
    removed = [];
    added = [];
  };
  for (const line of lines) {
    if (line[0] === "-") {
      if (added.length) flush();
      removed.push(line);
    } else if (line[0] === "+") {
      added.push(line);
    } else {
      flush();
      rows.push([line, line]);
    }
  }
  flush();
  return rows;
}

const KIND = { "+": "add", "-": "del", " ": "" };

function cells(line, number, kind) {
  if (!line) return [el("td", "no none"), el("td", "none")];
  return [el("td", `no ${kind}`, number === null ? "" : String(number)), el("td", kind, showHidden(line[3]))];
}

function fileTable(file, split) {
  const table = el("table", "diff");
  const body = document.createElement("tbody");
  const columns = split ? 4 : 3;
  // The first row fixes the widths of the columns.
  const group = document.createElement("colgroup");
  for (const name of split ? ["no", "", "no", ""] : ["no", "no", ""]) group.appendChild(el("col", name));
  table.appendChild(group);
  for (const hunk of file.hunks) {
    const head = el("tr", "hunk");
    const title = el("td", "", showHidden(hunk.header) || "⋯");
    title.colSpan = columns;
    head.appendChild(title);
    body.appendChild(head);
    if (split) {
      for (const [left, right] of sideBySide(hunk.lines)) {
        const row = document.createElement("tr");
        row.append(...cells(left, left && left[1], left ? KIND[left[0]] : ""), ...cells(right, right && right[2], right ? KIND[right[0]] : ""));
        body.appendChild(row);
      }
    } else {
      for (const line of hunk.lines) {
        const row = document.createElement("tr");
        const kind = KIND[line[0]];
        row.append(el("td", `no ${kind}`, line[1] === null ? "" : String(line[1])), el("td", "no", line[2] === null ? "" : String(line[2])), el("td", kind, `${line[0]} ${showHidden(line[3])}`));
        body.appendChild(row);
      }
    }
  }
  table.appendChild(body);
  return table;
}

function counts(file) {
  return [el("span", "plus", `+${file.added}`), el("span", "minus", `−${file.removed}`)];
}

function fileSection(file, split) {
  const section = el("section", "diff-file");
  const head = el("h3");
  const was = file.old_path ? `${showHidden(file.old_path)} → ` : "";
  head.append(el("span", "name", was + showHidden(file.path)), ...counts(file));
  section.appendChild(head);
  const words = [file.status === "changed" ? "" : { added: "New file.", deleted: "Deleted.", renamed: "Renamed." }[file.status] || "", file.note];
  if (words.some(Boolean)) section.appendChild(el("p", "why", words.filter(Boolean).join(" ")));
  if (!file.hunks.length) return section;
  const length = file.hunks.reduce((sum, hunk) => sum + hunk.lines.length, 0);
  if (length <= LONG_FILE) {
    section.appendChild(fileTable(file, split));
    return section;
  }
  const show = el("button", "link-button why", `Show ${length.toLocaleString("en")} lines`);
  show.type = "button";
  show.addEventListener("click", () => show.replaceWith(fileTable(file, split)));
  section.appendChild(show);
  return section;
}

export function summary(data) {
  const sum = (key) => data.files.reduce((total, file) => total + file[key], 0);
  const files = data.files.length === 1 ? "1 file" : `${data.files.length} files`;
  return `${files}, +${sum("added")} −${sum("removed")}${data.cut ? ", not all shown" : ""}`;
}

// get(path) asks the engine about the open chat, ask(source) starts the review, report(error) shows it.
export function createReview({ get, ask, report }) {
  const $ = (id) => document.getElementById(id);
  let source = "changes";
  let data = null;
  let split = false;
  let project = null;
  let loading = 0;
  let said = "";

  async function load(next = source) {
    const turn = (loading += 1);
    source = next;
    data = null;
    render("Reading the changes…");
    try {
      const found = await get(`review?source=${encodeURIComponent(next)}`);
      if (turn !== loading) return;
      data = found;
      render("");
    } catch (error) {
      if (turn !== loading) return;
      render(error.message || "The changes could not be read.");
    }
  }

  function render(message = said) {
    said = message;
    const name = data ? data.title : LOCAL.find((row) => row.value === source)?.label || source.replace("pr:", "#");
    $("review-source").textContent = showHidden(name);
    $("review-ask").disabled = !data?.files.length;
    $("review-sum").textContent = data ? summary(data) : "";
    $("review-split").textContent = split ? "One column" : "Side by side";
    $("review-split").setAttribute("aria-pressed", String(split));
    if (!data || !data.files.length) {
      $("review-files").replaceChildren();
      $("review-diff").replaceChildren(el("p", "muted", message || "Nothing changed here."));
      return;
    }
    const sections = data.files.map((file) => fileSection(file, split));
    const rows = data.files.map((file, at) => {
      const row = document.createElement("li");
      const open = el("button");
      open.type = "button";
      open.title = showHidden(file.path);
      // The end of a path says more than its start, so the start is what gets cut off.
      open.append(el("span", "name", `\u200e${showHidden(file.path)}\u200e`), ...counts(file));
      open.addEventListener("click", () => sections[at].scrollIntoView());
      row.appendChild(open);
      return row;
    });
    $("review-files").replaceChildren(...rows);
    $("review-diff").replaceChildren(...(data.note ? [el("p", "review-note", showHidden(data.note))] : []), ...sections);
    $("review-diff").scrollTop = 0;
  }

  async function choosePull() {
    try {
      const { pulls } = await get(PULLS);
      if (!pulls.length) return report(new Error("This repo has no open pull requests."));
      openMenu($("review-source"), "Open pull requests", pullRows(pulls, source), load);
    } catch (error) {
      report(error);
    }
  }

  async function askNow() {
    if (!data?.files.length || $("review-ask").disabled) return;
    $("review-ask").disabled = true;
    try {
      await ask(source);
    } catch (error) {
      report(error);
    } finally {
      $("review-ask").disabled = !data?.files.length;
    }
  }

  return {
    start() {
      $("review-source").addEventListener("click", () => {
        if (closeMenu()) return;
        openMenu($("review-source"), "What to review", sourceRows(source), (next) => (next === PULLS ? choosePull() : load(next)));
      });
      $("review-split").addEventListener("click", () => {
        split = !split;
        render();
      });
      $("review-reload").addEventListener("click", () => load());
      $("review-ask").addEventListener("click", askNow);
    },
    // Reads local changes anew each time the view opens; a pull request stays until Refresh.
    show(root) {
      // The facts of a chat can come later than the click, and then the project is not known yet.
      const moved = Boolean(root && project && root !== project);
      if (moved) source = "changes";
      if (moved || !data || !source.startsWith("pr:")) load();
      if (root) project = root;
    },
    ask: askNow,
  };
}
