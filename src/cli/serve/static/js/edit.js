// Writing the last message anew: its text goes into the message box, and a bar above says so. What
// was in the box before comes back afterwards.

import { el } from "./render.js";

// box is the bar, field the message box, chat() the open chat. post(chat, number, text) sends the
// new text for the message with this number and throws when it cannot; changed() follows a change
// of the field's text.
export function createEditor({ box, field, chat, post, changed, report, tell }) {
  let now = null; // { id, to, before, sending }

  function draw() {
    box.hidden = !now;
    if (!now) return box.replaceChildren();
    const words = el("div", "next-words");
    words.append(el("span", "next-label", "Editing your last message"), el("span", "next-text", now.files ? "Its files stay with it." : "Its answer is replaced."));
    const cancel = el("button", "link-button", "Cancel");
    cancel.type = "button";
    cancel.disabled = now.sending;
    cancel.addEventListener("click", () => leave());
    box.replaceChildren(words, cancel);
  }

  function put(text) {
    field.value = text;
    changed();
    field.focus();
  }

  function leave() {
    if (!now || now.sending) return false;
    const { before } = now;
    now = null;
    draw();
    put(before);
    return true;
  }

  return {
    leave,
    on: () => Boolean(now),
    begin(item) {
      if (now?.sending) return;
      const before = now ? now.before : field.value;
      now = { id: chat(), to: item.id, files: item.files.length > 0, before, sending: false };
      draw();
      put(item.text);
      tell("Editing your last message. Escape cancels.");
    },
    // Resolves true once the server took it.
    async send() {
      const text = field.value.trim();
      if (!now || now.sending || !text) return false;
      now.sending = true;
      draw();
      try {
        await post(now.id, now.to, text);
      } catch (error) {
        now.sending = false;
        draw();
        report(error);
        return false;
      }
      now.sending = false;
      return leave();
    },
  };
}
