// Suggests the project's files while an @name is typed in the message box.

import { el, showHidden } from "./render.js";

const PAUSE_MS = 80; // between the last letter and the question

// The @name that the caret is in: where it starts and ends, and the part before the caret.
export function nameAt(text, caret) {
  const found = /(?:^|[^\p{L}\p{N}_/\\@])@([^\s@]*)$/u.exec(text.slice(0, caret));
  if (!found) return null;
  const start = caret - found[1].length;
  return { start, end: caret + /^[^\s]*/.exec(text.slice(caret))[0].length, part: found[1] };
}

// field is the message box, box the list, find(part) answers the names, takes() if an @name counts
// here, changed() is told when the text did, tell(text) a screen reader.
export function createMentions({ field, box, find, takes, changed, tell }) {
  let names = [];
  let shownFor = ""; // the part that they were found for
  let at = 0;
  let asked = 0;
  let timer = 0;
  let closedAt = -1; // where the @name starts whose list was closed with Esc

  const now = () => (takes() && field.selectionStart === field.selectionEnd ? nameAt(field.value, field.selectionStart) : null);

  function close() {
    asked += 1; // an answer that is on its way comes too late
    clearTimeout(timer);
    names = [];
    box.hidden = true;
    box.replaceChildren();
    field.removeAttribute("aria-activedescendant");
  }

  function mark(next) {
    at = next;
    [...box.children].forEach((row, i) => row.setAttribute("aria-selected", String(i === at)));
    field.setAttribute("aria-activedescendant", `mention-${at}`);
    box.children[at].scrollIntoView?.({ block: "nearest" });
  }

  function show(found, part) {
    names = found;
    shownFor = part;
    box.replaceChildren(...names.map((name, i) => {
      const row = el("li", "mention");
      row.id = `mention-${i}`;
      row.setAttribute("role", "option");
      const cut = name.lastIndexOf("/") + 1;
      row.append(el("span", "mention-name", showHidden(name.slice(cut))), el("span", "mention-folder", showHidden(name.slice(0, cut))));
      row.addEventListener("mousedown", (event) => {
        event.preventDefault(); // the message box keeps the keyboard
        choose(i);
      });
      return row;
    }));
    box.hidden = false;
    mark(0);
    tell(`${names.length} ${names.length === 1 ? "file" : "files"}. Arrow keys choose, Enter or Tab takes one.`);
  }

  function choose(i) {
    const place = now();
    const name = names[i];
    close();
    if (!place) return;
    const rest = field.value.slice(place.end);
    const text = name + (/^\s/.test(rest) ? "" : " ");
    field.value = field.value.slice(0, place.start) + text + rest;
    const caret = place.start + name.length + (rest.startsWith("\n") ? 0 : 1);
    field.setSelectionRange(caret, caret);
    changed();
  }

  // After each change of the text or the caret.
  function look() {
    const place = now();
    if (!place) {
      closedAt = -1;
      if (!box.hidden || timer) close();
      return;
    }
    if (place.start === closedAt) return;
    const mine = (asked += 1);
    clearTimeout(timer);
    timer = setTimeout(async () => {
      let found = [];
      try {
        found = await find(place.part);
      } catch {
        // Without suggestions the name can still be typed.
      }
      if (mine !== asked) return;
      const same = now();
      if (!same || same.part !== place.part || !found.length || (found.length === 1 && found[0] === same.part)) close();
      else show(found, same.part);
    }, PAUSE_MS);
  }

  // True when the key was for the list and must do nothing else.
  function key(event) {
    if (box.hidden || event.isComposing || event.shiftKey || event.metaKey || event.ctrlKey || event.altKey) return false;
    const place = now();
    if (event.key !== "Escape" && place?.part !== shownFor) {
      close(); // more was typed, or the caret moved, since the list was made
      look();
      if (event.key !== "Tab") return false;
      event.preventDefault(); // it was meant for the list, and must not leave the message box
      return true;
    }
    if (event.key === "ArrowDown") mark((at + 1) % names.length);
    else if (event.key === "ArrowUp") mark((at + names.length - 1) % names.length);
    else if (event.key === "Enter" && names[at] === place.part) return close(), false; // it is written out: send
    else if (event.key === "Enter" || event.key === "Tab") choose(at);
    else if (event.key === "Escape") {
      closedAt = place?.start ?? -1;
      close();
    } else return false;
    event.preventDefault();
    event.stopPropagation(); // Esc must not also stop the running turn
    return true;
  }

  field.addEventListener("input", look);
  field.addEventListener("click", look);
  field.addEventListener("blur", close);
  return { key, close };
}
