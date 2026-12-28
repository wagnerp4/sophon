// The menus for the model and the access level, and the question whether to follow AGENTS.md.
// Every choice comes from the engine's list; the page only sends its name back.

import { el, showHidden } from "./render.js";

const ACCESS = {
  full: ["Full access", "Commands run without a sandbox."],
  "workspace-write": ["Project only", "Commands can write only inside the project."],
  "read-only": ["Read only", "Commands cannot write files."],
};
const BACKENDS = { ollama: "Ollama", lmstudio: "LM Studio", openai: "OpenAI", anthropic: "Anthropic", google: "Google" };
const LEVELS = { off: "Off", on: "On", minimal: "Minimal", low: "Low", medium: "Medium", high: "High", xhigh: "Extra high", max: "Maximum" };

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
    detail: (several ? backendName(item.backend) : "") + (item.asks ? " · cloud, asks first" : ""),
    current: item.current,
  }));
}

// How to get the models of the providers that have no key yet.
export function keyNote(options) {
  const names = (options.no_key || []).map(backendName);
  return names.length ? `For ${names.join(", ")} models, save a key with /key in sophon-cli chat, then start the app again.` : "";
}

export function backendName(backend) {
  return known(BACKENDS, backend) || backend;
}

function tokenCount(tokens) {
  return tokens % 1024 === 0 ? `${tokens / 1024}k` : tokens.toLocaleString("en");
}

export function contextLabel(context) {
  return context.tokens ? `${tokenCount(context.tokens)} context` : "Default context";
}

// 262144 tokens are 256k and 128000 are 128k: sizes come in both units, and use is shown in the unit of its size.
export function shortTokens(tokens, size) {
  const unit = size % 1000 === 0 ? 1000 : 1024;
  const short = (value, letter) => `${value < 10 ? value.toFixed(1).replace(".0", "") : Math.round(value)}${letter}`;
  if (tokens < unit) return String(tokens);
  return tokens < unit * unit ? short(tokens / unit, "k") : short(tokens / unit / unit, "M");
}

// How full the model's context is: { text, share in percent, level, title }. No alarm at a guessed size.
export function contextUse(filled, context) {
  const size = Math.max(1, Number(context.window) || 1);
  const known = Boolean(context.window_known);
  const share = Math.min(100, (filled / size) * 100);
  const words = `${known ? "" : "about "}${size.toLocaleString("en")} tokens`;
  const title = filled
    ? `The model's last reply used ${filled.toLocaleString("en")} of ${words}${known ? ` (${Math.round(share)}%)` : ""}. Click for details.`
    : `The model can see ${words} at once. Its use shows after the first reply.`;
  const level = !known || share < 70 ? "" : share < 90 ? "high" : "full";
  return { text: `${shortTokens(filled, size)}/${known ? "" : "~"}${shortTokens(size, size)}`, share, level, title };
}

export function reasoningLabel(reasoning) {
  return reasoning.name ? `Thinking ${(known(LEVELS, reasoning.name) || reasoning.name).toLowerCase()}` : "Thinking";
}

export function contextRows(options) {
  const last = options.context.length - 1;
  return options.context.map((item, index) => ({
    value: item.name,
    label: item.tokens ? `${tokenCount(item.tokens)} tokens` : "Default",
    detail: item.tokens ? (index === last ? "The most this model takes. Needs the most memory." : "") : "The model server decides.",
    current: item.current,
  }));
}

export function reasoningRows(options) {
  const usual = known(LEVELS, options.default_reasoning);
  return options.reasoning.map((item) => ({
    value: item.name,
    label: known(LEVELS, item.name) || "Default",
    detail: item.name === "default" && usual ? `The model's own setting: ${usual.toLowerCase()}.` : "",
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
export function openMenu(button, title, rows, choose, note = "") {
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
  if (note) menu.appendChild(el("p", "menu-note", note));
  menu.button = button;
  button.setAttribute("aria-expanded", "true");
  button.parentElement.appendChild(menu);
  menu.style.left = `${button.offsetLeft}px`;
  menu.addEventListener("keydown", (event) => onMenuKey(event, menu));
  for (const part of [menu, button]) part.addEventListener("mousedown", keepFocus);
  menu.addEventListener("focusout", (event) => {
    if (!menu.contains(event.relatedTarget) && event.relatedTarget !== button) closeMenu();
  });
  (menu.querySelector('[aria-checked="true"]') || menu.querySelector("button"))?.focus();
}

// Safari's engine, which draws the Mac app's window, gives a pressed button no focus. The menu would
// lose it and close before the click.
function keepFocus(event) {
  event.preventDefault();
}

export function closeMenu(focusButton = false) {
  const menu = document.getElementById("menu");
  if (!menu) return false;
  const { button } = menu;
  menu.id = ""; // removing it takes the focus out of it, which asks to close it once more
  menu.remove();
  button.removeEventListener("mousedown", keepFocus);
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

// Asks before a chat goes to a provider. agree() runs for a yes.
export function askCloud(dialog, model, dailyUsd, agree) {
  const button = (className, label, onClick) => {
    const node = el("button", className, label);
    node.type = "button";
    node.addEventListener("click", () => {
      dialog.close();
      onClick();
    });
    return node;
  };
  const name = backendName(model.backend);
  const cap = dailyUsd > 0 ? `Sophon stops at about $${dailyUsd.toFixed(2)} a day.` : "No daily limit is set.";
  const actions = el("div", "actions");
  actions.append(button("btn", "Stay local", () => {}), button("btn primary", `Use ${name}`, agree));
  dialog.replaceChildren(
    el("h2", "", `Send this chat to ${name}?`),
    el("p", "why", `${model.name} does not run on this computer. This whole chat, and the files and command output it reads, go to ${name}, which charges your API key. ${cap} New chats stay local.`),
    actions,
  );
  dialog.showModal();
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
