// Checks that a menu keeps the focus while the mouse presses in it. Safari's engine gives a pressed
// button no focus, and a menu that loses it closes, so without this the click would choose nothing.
import assert from "node:assert/strict";
import { closeMenu, openMenu } from "../../src/cli/serve/static/js/controls.js";

const nodes = new Set();
function node(tag) {
  const listeners = new Map();
  const made = {
    tag, id: "", children: [], style: {}, attributes: {}, parentElement: null,
    setAttribute(name, value) { this.attributes[name] = value; },
    append(...items) { items.forEach((item) => this.appendChild(item)); },
    appendChild(item) { this.children.push(item); item.parentElement = this; return item; },
    addEventListener(type, run) { listeners.set(type, (listeners.get(type) || new Set()).add(run)); },
    removeEventListener(type, run) { listeners.get(type)?.delete(run); },
    send(type, event = {}) { for (const run of [...(listeners.get(type) || [])]) run(event); },
    contains(item) { return item === this || this.children.some((child) => child.contains(item)); },
    querySelector(what) { return this.children.find((child) => (what === "button" ? child.tag === "button" : child.attributes["aria-checked"] === "true")); },
    remove() { nodes.delete(this); },
    focus() {},
  };
  nodes.add(made);
  return made;
}
globalThis.document = { createElement: node, getElementById: (id) => [...nodes].find((item) => item.id === id) };

// A press as Safari's engine does it: unless the page keeps it, the focus goes nowhere.
function press(target) {
  const menu = document.getElementById("menu");
  let kept = false;
  for (let at = target; at; at = at.parentElement) at.send("mousedown", { preventDefault() { kept = true; } });
  if (!kept) menu?.send("focusout", { relatedTarget: null });
  if (nodes.has(menu) || !menu?.contains(target)) target.send("click");
  return kept;
}

const button = node("button");
node("div").appendChild(button);
const chosen = [];
const open = () => openMenu(button, "Model", [{ value: "a", label: "a", current: true }, { value: "b", label: "b" }], (value) => chosen.push(value));
button.addEventListener("click", () => closeMenu() || open());

press(button);
const menu = document.getElementById("menu");
assert.ok(menu, "the button opens the menu");
press(menu.children.at(-1));
assert.deepEqual([chosen, document.getElementById("menu")], [["b"], undefined], "a row can be chosen");
press(button);
press(button);
assert.equal(document.getElementById("menu"), undefined, "the button closes its menu");
assert.equal(press(button), false, "without a menu a press is the browser's");
document.getElementById("menu").send("focusout", { relatedTarget: null });
assert.equal(document.getElementById("menu"), undefined, "leaving the menu closes it");
console.log("menu checks passed");
