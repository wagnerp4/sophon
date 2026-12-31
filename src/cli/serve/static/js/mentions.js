// Suggests the project's files while an @name is typed in the message box, and the commands after
// a "/" at its start.

import { commandAt } from "./commands.js";
import { el, showHidden } from "./render.js";

const PAUSE_MS = 80; // between the last letter and the question

// The @name that the caret is in: where it starts and ends, and the part before the caret.
export function nameAt(text, caret) {
  const found = /(?:^|[^\p{L}\p{N}_/\\@])@([^\s@]*)$/u.exec(text.slice(0, caret));
  if (!found) return null;
  const start = caret - found[1].length;
  return { start, end: caret + /^[^\s]*/.exec(text.slice(caret))[0].length, part: found[1] };
}

// field is the message box, box the list, find(part) answers the names, commands(part) the commands
// as [{ name, about, run }], takes() if an @name counts here, changed() is told when the text did,
// tell(text) a screen reader.
export function createMentions({ field, box, find, commands = async () => [], takes, changed, tell }) {
  let names = [];
  let found = []; // the commands of these names, or none for files
  let shownFor = ""; // the part that they were found for
  let at = 0;
  let asked = 0;
  let timer = 0;
  let closedAt = -1; // where the @name starts whose list was closed with Esc

  const now = () => {
    if (!takes() || field.selectionStart !== field.selectionEnd) return null;
    const command = commandAt(field.value, field.selectionStart);
    return command ? { ...command, sign: "/" } : nameAt(field.value, field.selectionStart);
  };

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

  function show(place, answer) {
    found = place.sign ? answer : [];
    names = place.sign ? answer.map((one) => one.name) : answer;
    shownFor = place.part;
    box.setAttribute("aria-label", place.sign ? "Commands" : "Files of the project");
    box.replaceChildren(...names.map((name, i) => {
      const row = el("li", "mention");
      row.id = `mention-${i}`;
      row.setAttribute("role", "option");
      const cut = name.lastIndexOf("/") + 1;
      const [title, more] = place.sign ? [`/${name}`, found[i].about] : [name.slice(cut), name.slice(0, cut)];
      row.append(el("span", "mention-name", showHidden(title)), el("span", "mention-folder", showHidden(more)));
      row.addEventListener("mousedown", (event) => {
        event.preventDefault(); // the message box keeps the keyboard
        choose(i);
      });
      return row;
    }));
    box.hidden = false;
    mark(0);
    tell(`${names.length} ${place.sign ? "command" : "file"}${names.length === 1 ? "" : "s"}. Arrow keys choose, Enter or Tab takes one.`);
  }

  function choose(i) {
    const place = now();
    const name = names[i];
    const run = found[i]?.run;
    close();
    if (!place) return;
    if (run) {
      field.value = field.value.slice(place.end).trimStart(); // what follows is no part of it
      changed();
      return void run();
    }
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
      let answer = [];
      try {
        answer = await (place.sign ? commands(place.part) : find(place.part));
      } catch {
        // Without suggestions the name can still be typed.
      }
      if (mine !== asked) return;
      const same = now();
      const whole = !place.sign && answer.length === 1 && answer[0] === place.part;
      if (!same || same.sign !== place.sign || same.part !== place.part || !answer.length || whole) close();
      else show(same, answer);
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
    else if (event.key === "Enter" && names[at] === place.part && !found[at]?.run) return close(), false; // it is written out: send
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
