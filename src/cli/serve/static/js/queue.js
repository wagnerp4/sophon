// The message that waits for the end of the running reply: one for each chat. It is kept in the page
// and sent by it. More text that is sent meanwhile joins it, so the model gets one message.

import { commandOf } from "./commands.js";
import { el, showHidden } from "./render.js";

const RETRY_MS = 400; // the server saves the chat before it takes the next message
const SLOWEST_MS = 5000; // each try waits longer than the one before
const MAX_FILES = 10; // as many as the server takes with one message

// box is the bar above the message field. chat() is the open chat, isBusy(chat) if a turn runs there,
// post(chat, text, files) sends and throws an error whose status is 409 while the server is busy,
// stop(chat) ends the turn, edit(chat, text, files) puts the message back into the field or answers
// false, and leave() gives the keyboard to the field, before a pressed button is gone.
export function createQueue({ box, chat, isBusy, post, stop, edit, leave, report, tell }) {
  const waiting = new Map();
  let drawn = "";

  function add(id, text, files) {
    const old = waiting.get(id);
    if ((old?.files.length || 0) + files.length > MAX_FILES) {
      report(`A message can take ${MAX_FILES} files.`);
      return false;
    }
    if (old?.sending) return false; // on its way: this one comes after it
    if (old && (commandOf(old.text) || commandOf(text))) {
      report("A message with a skill goes alone. Send this one when the waiting one is on its way.");
      return false;
    }
    waiting.set(id, { text: [old?.text, text].filter(Boolean).join("\n\n"), files: [...(old?.files || []), ...files], held: false, sending: false, tries: old?.tries || 0, timer: old?.timer || 0 });
    draw();
    tell("Your message is sent when the reply is done.");
    return true;
  }

  // Sends what waits in this chat if nothing keeps it.
  async function next(id) {
    const entry = waiting.get(id);
    if (!entry || entry.held || entry.sending || isBusy(id)) return;
    entry.sending = true;
    draw();
    try {
      await post(id, entry.text, entry.files);
      if (waiting.get(id) === entry) waiting.delete(id);
    } catch (error) {
      entry.sending = false;
      if (error.status === 409) {
        again(id, entry);
      } else {
        entry.held = true; // not again and again
        report(error);
        tell("Your message was not sent.");
      }
    }
    draw();
  }

  function again(id, entry) {
    if (entry.timer) return;
    entry.timer = setTimeout(() => {
      const now = waiting.get(id); // more text may have joined it
      if (!now) return;
      now.timer = 0;
      next(id);
    }, Math.min(RETRY_MS * 1.5 ** entry.tries, SLOWEST_MS));
    entry.tries += 1;
  }

  function hold(id) {
    const entry = waiting.get(id);
    if (!entry || entry.sending || entry.held) return;
    entry.held = true;
    draw();
    tell("Your message is kept and not sent.");
  }

  function now(id) {
    const entry = waiting.get(id);
    if (!entry || entry.sending) return;
    if (isBusy(id)) stop(id); // which says that the message is kept
    tell("Your message is sent now.");
    [entry.held, entry.tries] = [false, 0];
    leave();
    draw();
    next(id);
  }

  function back(id) {
    const entry = waiting.get(id);
    if (!entry || entry.sending) return;
    if (edit(id, entry.text, entry.files) === false) return;
    waiting.delete(id);
    draw();
  }

  function draw() {
    const id = chat();
    const entry = waiting.get(id);
    box.hidden = !entry;
    const look = entry ? JSON.stringify([id, entry.text, entry.files.length, entry.held, entry.sending]) : "";
    if (look === drawn) return; // a button that is pressed or has the keyboard stays
    drawn = look;
    if (!entry) return box.replaceChildren();
    const words = el("div", "next-words");
    const count = entry.files.length;
    const files = count ? `${count} file${count === 1 ? "" : "s"}` : "";
    const label = entry.sending ? "Sending" : entry.held ? "Not sent" : "Next message";
    words.append(el("span", "next-label", label), el("span", "next-text", [showHidden(entry.text), files].filter(Boolean).join(" · ")));
    const button = (name, title, run) => {
      const made = el("button", "link-button", name);
      made.type = "button";
      made.title = title;
      made.disabled = entry.sending;
      made.addEventListener("click", () => run(id));
      return made;
    };
    box.replaceChildren(
      words,
      button(entry.held ? "Send" : "Send now", entry.held ? "Send this message" : "Stop the reply and send this message", now),
      button("Edit", "Put it back into the message box", back),
    );
  }

  return {
    add, next, hold, draw,
    has: (id) => waiting.has(id),
    waits: (id) => waiting.has(id) && !waiting.get(id).held,
    all: () => [...waiting.keys()],
    forget(id) {
      waiting.delete(id);
      draw();
    },
  };
}
