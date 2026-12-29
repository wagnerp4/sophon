// The settings of the app: how to send, the keys, and which tools are on. The server names every
// setting and says what it is; a key goes to it once and never comes back.

import { el } from "./render.js";

const SECTIONS = [["general", "General"], ["keys", "Keys"], ["tools", "Tools"], ["about", "About"]];

export function keyState(key) {
  if (key.removable) return "Saved";
  return key.saved ? `Set as ${key.outside} where Sophon was started` : "No key";
}

// Whether a key press in the message box sends the message. "command": Enter starts a new line.
export function sends(event, choice, onMac) {
  if (event.key !== "Enter" || event.isComposing || event.shiftKey) return false;
  return choice !== "command" || (onMac ? event.metaKey : event.ctrlKey);
}

// load() and save(kind, name, value) answer with all settings. changed(settings) runs after each,
// and report(text) when a change fails after the dialog was closed.
export function createSettings({ dialog, onMac, load, save, changed, report }) {
  let data = null;
  let section = SECTIONS[0][0];
  let said = { text: "", bad: false, at: "" };
  let entering = ""; // the key whose field is open
  let checking = ""; // the key that is being checked and saved
  let busy = false;

  function button(id, className, label, onClick) {
    const node = el("button", className, label);
    node.type = "button";
    node.id = id;
    node.disabled = Boolean(checking) && !id.startsWith("set-tab-") && id !== "set-close";
    node.addEventListener("click", onClick);
    return node;
  }

  // Shows the answer. The focus goes to the control named next, or to the one named back when the
  // change failed: Safari's engine gives none to a button that is clicked.
  async function change(kind, name, value, next, back = next) {
    if (busy) return;
    busy = true;
    if (kind === "key" && value) {
      checking = name;
      said = { text: "", bad: false, at: "" };
      draw(null);
    }
    try {
      const answer = await save(kind, name, value);
      data = answer;
      entering = "";
      said = { text: answer.said || "", bad: false, at: name };
      changed(data);
    } catch (error) {
      said = { text: error.message || "The setting could not be saved.", bad: true, at: name };
      if (checking) [section, entering] = ["keys", name]; // the user may be somewhere else by now
    } finally {
      busy = false;
      checking = "";
    }
    if (said.bad && !dialog.open) report(said.text);
    draw(said.bad ? back : next);
  }

  function row(name, about, control, id = "") {
    const node = el("div", "set-row");
    const words = el("div", "set-words");
    words.append(el("strong", "", name), el("p", "muted", about));
    if (said.text && said.at === id && id) words.append(note());
    node.append(words, control);
    return node;
  }

  function note() {
    const node = el("p", said.bad ? "danger" : "said", said.text);
    node.setAttribute("role", "status");
    return node;
  }

  function onOff(name, id, on, onClick) {
    const node = button(id, "switch", "", onClick);
    node.setAttribute("role", "switch");
    node.setAttribute("aria-checked", String(on));
    node.setAttribute("aria-label", name);
    return node;
  }

  function general() {
    const command = onMac ? "⌘Enter" : "Ctrl+Enter";
    const on = data.send === "command";
    const about = `Enter then starts a new line. Off: Enter sends, and Shift+Enter starts a new line.`;
    return [row(`Send with ${command}`, about, onOff(`Send with ${command}`, "set-send", on, () => change("send", "send", on ? "enter" : "command", "set-send")), "send")];
  }

  function keyRow(key) {
    const actions = el("div", "set-actions");
    if (checking === key.id) return row(key.name, "Checking and saving the key.", actions, key.id);
    if (entering === key.id) return row(key.name, "Paste the key. It is saved on this computer and not shown again.", keyForm(key), key.id);
    actions.append(button(`set-key-${key.id}`, "btn", key.saved ? "Replace" : "Add key", () => {
      entering = key.id;
      said = { text: "", bad: false, at: "" };
      draw(`set-value-${key.id}`);
    }));
    if (key.removable) actions.append(button(`set-drop-${key.id}`, "btn", "Remove", () => change("key", key.id, null, `set-key-${key.id}`)));
    return row(key.name, keyState(key), actions, key.id);
  }

  function keyForm(key) {
    const form = el("form", "set-actions");
    const field = el("input", "set-key");
    field.id = `set-value-${key.id}`;
    field.type = "password";
    field.autocomplete = "off";
    field.maxLength = 1000;
    field.setAttribute("aria-label", `Key for ${key.name}`);
    const keep = el("button", "btn primary", "Save");
    keep.type = "submit";
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      const value = field.value.trim();
      if (value) change("key", key.id, value, `set-key-${key.id}`, `set-value-${key.id}`);
    });
    form.append(field, keep, button(`set-stop-${key.id}`, "btn", "Cancel", () => {
      entering = "";
      draw(`set-key-${key.id}`);
    }));
    if (key.page) {
      const link = el("a", "", "Get a key");
      link.href = key.page;
      link.title = key.page;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      form.append(link);
    }
    return form;
  }

  function toolRow(tool) {
    const about = tool.on && tool.needs ? `${tool.about} ${tool.needs}` : tool.about;
    return row(tool.name, about, onOff(tool.name, `set-tool-${tool.id}`, tool.on, () => change("tool", tool.id, !tool.on, `set-tool-${tool.id}`)), tool.id);
  }

  const bodies = {
    general,
    keys: () => [
      el("p", "why", `Keys are kept in ${data.key_file}. A cloud model still asks before a chat goes to it.`),
      ...data.keys.map(keyRow),
    ],
    tools: () => [
      el("p", "why", "What the model can use, in every chat. A tool that is on still asks before it does something that needs your permission."),
      ...data.tools.map(toolRow),
    ],
    about: () => [row("Sophon", `Version ${data.version}`, el("span")), row("Settings", data.settings_file, el("span"))],
  };

  function draw(focus) {
    const held = document.activeElement?.id;
    const scrolled = dialog.querySelector(".set-body")?.scrollTop || 0;
    const nav = el("nav", "set-nav");
    nav.setAttribute("aria-label", "Sections");
    for (const [id, name] of SECTIONS) {
      const tab = button(`set-tab-${id}`, "", name, () => {
        section = id;
        entering = "";
        said = { text: "", bad: false, at: "" };
        draw(`set-tab-${id}`);
        dialog.querySelector(".set-body").scrollTop = 0;
      });
      tab.setAttribute("aria-current", String(section === id));
      nav.append(tab);
    }
    const body = el("div", "set-body");
    body.append(...bodies[section]());
    const head = el("div", "set-head");
    head.append(el("h2", "", "Settings"), button("set-close", "btn", "Close", () => dialog.close()));
    dialog.replaceChildren(head, nav, body);
    body.scrollTop = scrolled;
    // The control named is not there when the user went to another section meanwhile.
    const control = document.getElementById(focus) || (held && document.getElementById(held));
    if (focus !== null) control?.focus();
  }

  return {
    async open() {
      if (dialog.open) return;
      data = await load();
      changed(data);
      entering = "";
      said = { text: "", bad: false, at: "" };
      if (dialog.open) return; // asked for twice
      draw(null);
      dialog.showModal();
      document.getElementById(`set-tab-${section}`)?.focus();
    },
  };
}
