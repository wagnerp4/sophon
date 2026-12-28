// A page without a browser, for the Map view's checks: elements by id, and a canvas pen that
// remembers what it drew.
export function fakePage() {
  const page = {};
  const node = () => ({
    children: [], hidden: false, disabled: false, style: {}, attributes: {}, text: "",
    append(...items) { this.children.push(...items); },
    appendChild(item) { this.children.push(item); return item; },
    replaceChildren(...items) { this.children = items; this.scrollTop = 0; },
    contains(item) { return Boolean(item) && this.children.some((row) => row === item || row.children.includes(item)); },
    focus() { document.activeElement = this; },
    get firstChild() { return this.children[0]; },
    set textContent(value) { this.children = []; this.text = value; },
    get textContent() { return this.text + this.children.map((item) => item.textContent).join(""); },
    setAttribute(name, value) { this.attributes[name] = value; },
    addEventListener(type, run) { this[`on ${type}`] = run; },
    clientWidth: 0, clientHeight: 0,
  });
  globalThis.document = { createElement: node, getElementById: (id) => (page[id] ||= node()) };
  globalThis.requestAnimationFrame = (run) => run();
  globalThis.ResizeObserver = class { observe() {} };
  return { page, node };
}

export const settle = () => new Promise((resolve) => setTimeout(resolve));
