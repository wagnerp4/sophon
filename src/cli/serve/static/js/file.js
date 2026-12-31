// A file of the project, to look at: its text with line numbers, the text of a document, or a
// picture. It is read only.

import { el, showHidden } from "./render.js";

// get(path, part, line) resolves to a part of the file, or for a line that is not 0 to the one that
// has it. mention(path) puts it into the message.
export function createFileView({ dialog, get, mention, report }) {
  let turn = 0;

  function button(className, label, onClick) {
    const node = el("button", className, label);
    node.type = "button";
    node.addEventListener("click", onClick);
    return node;
  }

  function linesOf(shown, line) {
    const box = el("div", "file-lines");
    const texts = shown.text.split("\n");
    if (shown.text.endsWith("\n")) texts.pop();
    texts.forEach((text, index) => {
      const number = shown.line + index;
      const here = number === line ? " here" : "";
      const count = el("span", `number${here}`, String(number));
      count.setAttribute("aria-hidden", "true");
      box.append(count, el("span", `line${here}`, text || " "));
    });
    return box;
  }

  function add(body, shown, line) {
    if (shown.kind === "image") {
      const image = el("img");
      image.src = `data:image/jpeg;base64,${shown.picture}`;
      image.alt = shown.path;
      body.appendChild(image);
    } else body.appendChild(shown.kind === "text" ? linesOf(shown, line) : el("pre", "", shown.text));
    if (!shown.next) return;
    const more = button("btn file-more", "Show more", async () => {
      const mine = turn;
      more.disabled = true;
      try {
        const next = await get(shown.path, shown.next);
        if (mine !== turn) return;
        more.remove();
        add(body, next, line);
        body.focus({ preventScroll: true }); // the button that had it is gone
      } catch (error) {
        more.disabled = false;
        report(error);
      }
    });
    body.appendChild(more);
  }

  // Shows a file; line: the one to bring into view, or 0.
  async function open(path, line = 0) {
    const mine = (turn += 1);
    let shown;
    const body = el("div", "file-body");
    body.tabIndex = 0;
    body.setAttribute("role", "region");
    body.setAttribute("aria-labelledby", "file-title");
    try {
      shown = await get(path, 1, line);
      if (mine !== turn) return;
      if (shown.part > 1) body.appendChild(button("btn file-more", "Show from the start", () => open(shown.path)));
      add(body, shown, line);
    } catch (error) {
      if (mine === turn) report(error);
      return;
    }
    const title = el("h2", "", showHidden(shown.path));
    title.id = "file-title";
    const actions = el("div", "actions");
    actions.append(
      button("btn", "Mention in the message", () => {
        dialog.close();
        mention(shown.path);
      }),
      button("btn primary", "Close", () => dialog.close()),
    );
    dialog.replaceChildren(title, body, actions);
    if (!dialog.open) dialog.showModal();
    body.focus();
    body.querySelector(".here")?.scrollIntoView({ block: "center" });
  }

  return {
    open,
    // Another chat is open: this file is not one of it, and one that is on its way does not show there.
    stop() {
      turn += 1;
      if (dialog.open) dialog.close();
    },
  };
}
