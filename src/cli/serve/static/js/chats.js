// The list of chats: open one, give it another name, delete it. Titles are text, never markup.

import { el, icon } from "./render.js";

let pressed = false;
if (typeof document !== "undefined") {
  for (const type of ["pointerdown", "pointerup", "pointercancel"]) {
    document.addEventListener(type, () => (pressed = type === "pointerdown"), true);
  }
}

// rows: [{ id, title, state, current }]; state is idle, running or attention.
// actions: select(id), rename(id, title) and remove(id); the last two return promises.
export function renderChatList(list, rows, actions) {
  list.current = rows;
  const edited = list.editing && rows.find((row) => row.id === list.editing.id);
  if (list.editing && !edited) list.editing = null; // the chat is gone
  const signature = JSON.stringify([rows, list.editing]);
  if (list.signature === signature) return; // keeps the keyboard focus on the list
  // A name that is being typed, or a question that is open, must not be rebuilt under the user.
  if (edited && list.shownEdit === JSON.stringify(list.editing)) return;
  list.signature = signature;
  list.shownEdit = JSON.stringify(list.editing);
  const edit = (id, mode, back) => {
    list.editing = id ? { id, mode } : null;
    renderChatList(list, rows, actions);
    if (back) list.querySelector(`[data-chat="${CSS.escape(back)}"]`)?.focus();
  };
  edit.open = (id) => list.editing?.id === id && list.editing.mode === "rename";
  edit.gone = (id) => !list.current.some((entry) => entry.id === id);
  const focused = list.contains(document.activeElement) ? document.activeElement.dataset.chat : "";
  list.replaceChildren(...rows.map((row) => chatRow(row, row === edited ? list.editing.mode : "", edit, actions)));
  if (focused) list.querySelector(`[data-chat="${CSS.escape(focused)}"]`)?.focus();
  list.querySelector("[data-first]")?.focus();
  list.querySelector("input")?.select();
}

function chatRow(row, mode, edit, actions) {
  const item = el("li");
  if (mode === "rename") item.appendChild(nameField(row, edit, actions));
  else if (mode === "delete") item.appendChild(deleteQuestion(row, edit, actions));
  else {
    const open = el("button", "chat", row.title);
    open.type = "button";
    open.title = row.title;
    open.dataset.chat = row.id;
    open.dataset.state = row.state;
    if (row.state !== "idle") open.appendChild(el("span", "visually-hidden", row.state === "attention" ? " (needs your answer)" : " (working)"));
    if (row.current) open.setAttribute("aria-current", "true");
    open.addEventListener("click", () => actions.select(row.id));
    item.appendChild(open);
    if (row.editable) {
      item.appendChild(iconButton("rename", `Rename ${row.title}`, () => edit(row.id, "rename")));
      item.appendChild(iconButton("delete", `Delete ${row.title}`, () => edit(row.id, "delete")));
    }
  }
  return item;
}

function iconButton(name, label, onClick) {
  const node = el("button", "row-action");
  node.type = "button";
  node.title = name === "rename" ? "Rename" : "Delete";
  node.setAttribute("aria-label", label);
  node.appendChild(icon(name));
  node.addEventListener("click", onClick);
  return node;
}

function nameField(row, edit, actions) {
  const input = el("input", "chat-name");
  input.value = row.title;
  input.maxLength = 80;
  input.dataset.first = "";
  input.setAttribute("aria-label", "Name of the chat");
  let done = false;
  const finish = (save, back) => {
    if (done || edit.gone(row.id)) return; // the chat can be gone meanwhile
    done = true; // removing the field makes it lose the focus, which calls this again
    const title = input.value.trim();
    if (save && title && title !== row.title) {
      row.title = title;
      actions.rename(row.id, title);
    }
    if (edit.open(row.id)) edit(null, "", back); // not when another row is edited by now
  };
  input.addEventListener("blur", () => {
    // The list is built anew after the press that took the focus, or its click would be lost.
    if (pressed) document.addEventListener("pointerup", () => setTimeout(() => finish(true)), { once: true });
    else finish(true);
  });
  onEscape(input, () => finish(false, row.id));
  input.addEventListener("keydown", (event) => {
    if (event.key !== "Enter" || event.isComposing) return;
    event.preventDefault(); // or the chat that gets the focus opens
    finish(true, row.id);
  });
  return input;
}

function deleteQuestion(row, edit, actions) {
  const box = el("div", "delete-chat");
  box.setAttribute("role", "group");
  box.setAttribute("aria-label", `Delete ${row.title}?`);
  box.appendChild(el("span", "", "Delete this chat?"));
  const answer = (className, label, onClick) => {
    const node = el("button", className, label);
    node.type = "button";
    node.addEventListener("click", onClick);
    box.appendChild(node);
    return node;
  };
  answer("link-button danger", "Delete", () => {
    edit(null);
    actions.remove(row.id);
  });
  answer("link-button", "Keep", () => edit(null, "", row.id)).dataset.first = "";
  onEscape(box, () => edit(null, "", row.id));
  return box;
}

// Esc ends the edit here; it must not also stop the running turn.
function onEscape(node, action) {
  node.addEventListener("keydown", (event) => {
    if (event.key !== "Escape") return;
    event.stopPropagation();
    event.preventDefault();
    action();
  });
}
