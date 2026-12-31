// The search field above the list of chats. What it finds takes the place of the list until the
// field is empty again.

import { el } from "./render.js";

const PAUSE_MS = 200; // after the last key
const MIN_CHARS = 2;

const isShort = (text) => [...text].length < MIN_CHARS; // characters, as the server counts

// The text with each of the words marked. Text only, never markup.
export function marked(text, asked) {
  const words = asked.split(/\s+/).filter(Boolean).map((word) => word.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"));
  if (!words.length) return [el("span", "", text)];
  const parts = text.split(new RegExp(`(${words.join("|")})`, "giu"));
  return parts.map((part, index) => (index % 2 ? el("mark", "", part) : el("span", "", part))).filter((node) => node.textContent);
}

// field is the search field, list the place for what is found, chats the list of all chats.
// ask(words) resolves to { chats, cut }, open(id, seq) shows a chat at a message, leave() gives the
// keyboard back when there is nothing to search, tell(text) says it to a screen reader.
export function createFind({ field, list, chats, ask, open, leave, report, tell }) {
  let timer = 0;
  let asked = "";
  let answered = ""; // the words that the list is about
  let turn = 0;

  function show(found) {
    answered = asked;
    list.replaceChildren(...found.chats.map(row));
    if (!found.chats.length) list.appendChild(el("li", "found-none", "Nothing found."));
    if (found.cut) list.appendChild(el("li", "found-none", "There may be more. Use more words to find it."));
    list.hidden = false;
    chats.hidden = true;
    const count = found.chats.length;
    tell(count ? `${count} chat${count === 1 ? "" : "s"} found. The down arrow goes to them.` : "Nothing found.");
  }

  function row(chat) {
    const item = el("li");
    const button = el("button", "found");
    button.type = "button";
    const title = el("span", "found-title");
    title.append(...marked(chat.title, asked));
    button.appendChild(title);
    if (chat.message) {
      const line = el("span", "found-text");
      line.append(el("span", "found-who", chat.message.who === "you" ? "You: " : "Sophon: "), ...marked(chat.message.text, asked));
      button.appendChild(line);
      if (chat.count > 1) button.appendChild(el("span", "found-more", `and ${chat.count - 1} more in this chat`));
    }
    button.addEventListener("click", () => open(chat.id, chat.message?.seq));
    item.appendChild(button);
    return item;
  }

  async function look() {
    const mine = (turn += 1);
    asked = field.value.trim();
    if (isShort(asked)) return hide();
    try {
      const found = await ask(asked);
      if (mine === turn) show(found);
    } catch (error) {
      if (mine !== turn) return;
      asked = ""; // Enter tries once more
      report(error);
    }
  }

  function hide() {
    turn += 1; // an answer that is on its way comes too late
    asked = answered = "";
    list.hidden = true;
    chats.hidden = false;
    list.replaceChildren();
  }

  function clear(event) {
    event.preventDefault();
    event.stopPropagation(); // it must not also stop the turn
    clearTimeout(timer);
    field.value = "";
    hide();
    field.focus();
  }

  list.addEventListener("keydown", (event) => {
    if (event.key === "Escape") return clear(event);
    const step = { ArrowDown: 1, ArrowUp: -1 }[event.key];
    if (!step) return;
    event.preventDefault();
    const buttons = [...list.querySelectorAll("button")];
    (buttons[buttons.indexOf(document.activeElement) + step] || (step < 0 ? field : null))?.focus();
  });
  field.addEventListener("input", () => {
    clearTimeout(timer);
    if (isShort(field.value.trim())) return hide();
    timer = setTimeout(look, PAUSE_MS);
  });
  field.addEventListener("keydown", (event) => {
    if (event.isComposing) return;
    if (event.key === "Escape") {
      if (field.value) clear(event);
      else {
        event.preventDefault();
        event.stopPropagation();
        leave();
      }
    } else if (event.key === "Enter" || event.key === "ArrowDown") {
      event.preventDefault();
      const first = list.hidden ? null : list.querySelector("button");
      if (event.key === "Enter") {
        if (answered === field.value.trim()) return first?.click();
        clearTimeout(timer); // what shows is the answer to other words
        if (asked !== field.value.trim()) look(); // else the answer is on its way
      } else first?.focus();
    }
  });
}
