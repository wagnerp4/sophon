// The menus for the model and the access level, and the question whether to follow AGENTS.md.
// Every choice comes from the engine's list; the page only sends its name back.

import { el, showHidden } from "./render.js";

const ACCESS = {
  full: ["Full access", "Commands run without a sandbox."],
  "workspace-write": ["Project only", "Commands can write only inside the project."],
  "read-only": ["Read only", "Commands cannot write files."],
};
const BACKENDS = { ollama: "Ollama", lmstudio: "LM Studio" };

// A project names its own sandboxes, so a name can also be one that every object has.
const known = (names, name) => (Object.hasOwn(names, name) ? names[name] : null);

export function accessLabel(profile) {
  if (!profile) return "No sandbox profile";
  return known(ACCESS, profile)?.[0] || `Sandbox: ${profile}`;
}

// What the model menu lists, grouped by the server that runs the model.
export function modelRows(options) {
  const several = new Set(options.models.map((item) => item.backend)).size > 1;
  return options.models.map((item) => ({
    value: item.id,
    label: item.name,
    detail: several ? known(BACKENDS, item.backend) || item.backend : "",
    current: item.current,
  }));
}

// The other projects of the native window. The last row asks for a folder with the system's dialog.
export function projectRows(options) {
  const rows = options.projects.map((item) => ({ value: item.path, label: item.name, detail: item.path, current: item.current }));
  return [...rows, { value: null, label: "Choose a folder", detail: "", current: false }];
}

export function accessRows(options) {
  return options.access.profiles.map((item) => {
    const [label, detail] = known(ACCESS, item.name) || [item.name, `A sandbox of this project (${item.mode}).`];
    return { value: item.name, label, detail: item.network ? detail : `${detail} No network.`, current: item.current };
  });
}

// Opens a menu above its button. choose(value) runs for a row that is not the current one.
export function openMenu(button, title, rows, choose) {
  closeMenu();
  const menu = el("div", "menu");
  menu.id = "menu";
  menu.setAttribute("role", "menu");
  menu.setAttribute("aria-label", title);
  menu.appendChild(el("p", "menu-title", title));
  for (const row of rows) {
    const item = el("button", "menu-row");
    item.type = "button";
    item.setAttribute("role", "menuitemradio");
    item.setAttribute("aria-checked", String(row.current));
    item.appendChild(el("span", "menu-label", row.label));
    if (row.detail) item.appendChild(el("span", "menu-detail", row.detail));
    item.addEventListener("click", () => {
      closeMenu(true);
      if (!row.current) choose(row.value);
    });
    menu.appendChild(item);
  }
  if (rows.length === 0) menu.appendChild(el("p", "menu-detail", "No model is available. Start Ollama or LM Studio."));
  menu.button = button;
  button.setAttribute("aria-expanded", "true");
  button.parentElement.appendChild(menu);
  menu.style.left = `${button.offsetLeft}px`;
  menu.addEventListener("keydown", (event) => onMenuKey(event, menu));
  menu.addEventListener("focusout", (event) => {
    if (!menu.contains(event.relatedTarget) && event.relatedTarget !== button) closeMenu();
  });
  (menu.querySelector('[aria-checked="true"]') || menu.querySelector("button"))?.focus();
}

export function closeMenu(focusButton = false) {
  const menu = document.getElementById("menu");
  if (!menu) return false;
  const { button } = menu;
  menu.id = ""; // removing it takes the focus out of it, which asks to close it once more
  menu.remove();
  button.setAttribute("aria-expanded", "false");
  if (focusButton) button.focus();
  return true;
}

function onMenuKey(event, menu) {
  const rows = [...menu.querySelectorAll("button")];
  const step = { ArrowDown: 1, ArrowUp: -1 }[event.key];
  if (event.key === "Escape") closeMenu(true);
  else if (step) rows.at((rows.indexOf(document.activeElement) + step) % rows.length)?.focus();
  else return;
  event.preventDefault();
  event.stopPropagation(); // Esc closes the menu; it must not also stop the running turn
}

// Shows what AGENTS.md says before the user decides. decide(true or false) runs for an answer.
export function openRules(dialog, rules, decide) {
  const close = () => dialog.close();
  const button = (className, label, onClick) => {
    const node = el("button", className, label);
    node.type = "button";
    node.addEventListener("click", () => {
      close();
      onClick();
    });
    return node;
  };
  const text = rules.trusted
    ? "Sophon follows the instructions below in this project."
    : "Follow it only if you trust who wrote it: it tells Sophon how to work here. This project's own skills and Sophon settings then apply too, also when these files change later.";
  const files = el("div", "rules-files");
  if (rules.limit) files.appendChild(el("p", "why", `This is more than the ${rules.limit.toLocaleString("en")} characters that Sophon reads, so parts of it are left out.`));
  for (const file of rules.files) {
    files.appendChild(el("p", "path", showHidden(file.path) + (file.note ? ` (${file.note})` : "")));
    files.appendChild(el("pre", "result", showHidden(file.text)));
  }
  const actions = el("div", "actions");
  if (rules.trusted) actions.append(button("btn", "Stop following it", () => decide(false)), button("btn primary", "Close", () => {}));
  else actions.append(button("btn", "Not now", () => {}), button("btn primary", "Follow AGENTS.md", () => decide(true)));
  dialog.replaceChildren(el("h2", "", rules.trusted ? "AGENTS.md is followed" : "Follow this project's AGENTS.md?"), el("p", "why", text), files, actions);
  dialog.showModal();
}
