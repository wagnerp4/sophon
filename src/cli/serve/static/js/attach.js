// Files for the next message: the + button, drag and drop, and paste. Each chat keeps its own until
// they are sent. The bytes go to the server at once; the message then only names them.

import { el, showHidden } from "./render.js";

export const MAX_BYTES = 25 * 1024 * 1024;
const MAX_FILES = 10;
const MAX_IMAGE_BYTES = 2_000_000; // ten of them still fit into one request to a provider
const MAX_IMAGE_SIDE = 2400;
const SENT_AS_THEY_ARE = ["image/png", "image/jpeg", "image/gif", "image/webp"];

export function sizeText(bytes) {
  if (bytes < 1000) return `${bytes} B`;
  if (bytes < 999_500) return `${Math.round(bytes / 1000)} KB`;
  return `${(bytes / 1_000_000).toFixed(1)} MB`;
}

// What a file's chip says, and whether it is a warning.
export function chipNote(file, seesImages) {
  if (file.state === "loading") return ["Adding", false];
  if (file.state === "failed") return [file.error, true];
  if (file.kind === "image" && !seesImages) return ["This model cannot see images", true];
  if (!file.readable) return [`Sophon cannot read ${file.kind}`, true];
  return [`${file.kind === "text" ? "Text" : file.kind === "image" ? "Image" : file.kind}, ${sizeText(file.size)}`, false];
}

// Makes a picture small enough to send. One that the browser cannot open stays as it is.
export async function fitImage(file, draw = redraw) {
  if (!file.type.startsWith("image/") || file.type === "image/svg+xml") return file;
  if (SENT_AS_THEY_ARE.includes(file.type) && file.size <= MAX_IMAGE_BYTES) {
    if (/\.(png|jpe?g|gif|webp)$/i.test(file.name)) return file;
    const ending = file.type.slice(6).replace("jpeg", "jpg"); // as with a .jfif: Sophon goes by the name
    return new File([file], `${file.name.replace(/\.[^.]*$/, "") || "image"}.${ending}`, { type: file.type });
  }
  try {
    const blob = await draw(file);
    if (!blob) return file;
    return new File([blob], `${file.name.replace(/\.[^.]*$/, "") || "image"}.jpg`, { type: "image/jpeg" });
  } catch {
    return file;
  }
}

async function redraw(file) {
  const picture = await createImageBitmap(file);
  const scale = Math.min(1, MAX_IMAGE_SIDE / Math.max(picture.width, picture.height));
  const canvas = document.createElement("canvas");
  canvas.width = Math.max(1, Math.round(picture.width * scale));
  canvas.height = Math.max(1, Math.round(picture.height * scale));
  const pen = canvas.getContext("2d");
  pen.fillStyle = "#fff"; // a JPEG has no transparency
  pen.fillRect(0, 0, canvas.width, canvas.height);
  pen.drawImage(picture, 0, 0, canvas.width, canvas.height);
  picture.close();
  return new Promise((resolve) => canvas.toBlob(resolve, "image/jpeg", 0.88));
}

// chat() is the id of the open chat, send(chat, file) keeps a file there and answers what it is,
// drop(chat, id) forgets it, seesImages() asks about the model of now, takes() if this view sends
// files, report(text) tells the user, tell(text) a screen reader. field has the keyboard afterwards.
export function createAttachments({ box, chat, send, drop, seesImages, takes, report, tell, field }) {
  const chats = new Map();
  const mine = (id = chat()) => chats.get(id) || [];
  let drawn = [];

  function draw() {
    box.hidden = !takes() || mine().length === 0;
    const now = mine().map((file) => [file, file.name, ...chipNote(file, seesImages())]);
    // The page draws often while a reply comes in. A chip that was pressed or has the keyboard stays.
    if (now.length === drawn.length && now.every((chip, i) => chip.every((part, k) => part === drawn[i][k]))) return;
    drawn = now;
    box.replaceChildren(...now.map(([file, , note, bad]) => {
      const chip = el("li", "chip");
      const words = el("div", "chip-words");
      words.append(el("span", "chip-name", showHidden(file.name)), el("span", bad ? "chip-note bad" : "chip-note", note));
      const gone = el("button", "chip-gone", "×");
      gone.type = "button";
      gone.setAttribute("aria-label", `Remove ${showHidden(file.name)}`);
      gone.addEventListener("click", () => {
        remove(file);
        field.focus();
      });
      chip.append(words, gone);
      return chip;
    }));
  }

  function remove(file) {
    const id = [...chats.keys()].find((key) => mine(key).includes(file));
    if (id === undefined) return;
    chats.set(id, mine(id).filter((other) => other !== file));
    if (file.id) drop(id, file.id).catch(() => {}); // it goes with the chat in any case
    draw();
  }

  async function add(files) {
    const id = chat();
    if (!id) return void report("The chat is not open yet. Try again in a moment.");
    const room = MAX_FILES - mine(id).length;
    if (files.length > room) report(`A message can take ${MAX_FILES} files.`);
    const added = [...files].slice(0, Math.max(0, room)).map((file) => ({ name: file.name || "file", size: file.size, state: "loading", file }));
    chats.set(id, [...mine(id), ...added]);
    draw();
    for (const entry of added) await load(id, entry); // one after the other: they can be large
  }

  async function load(id, entry) {
    if (!mine(id).includes(entry)) return; // removed before its turn came
    try {
      const file = await fitImage(entry.file);
      if (file.size > MAX_BYTES) throw new Error("Larger than 25 MB");
      if (!file.size) throw new Error("This file is empty");
      const kept = await send(id, file);
      Object.assign(entry, kept, { state: "ready" });
      if (!mine(id).includes(entry)) drop(id, kept.id).catch(() => {});
    } catch (error) {
      // A folder cannot be read as a file; the browser says so in words of its own.
      Object.assign(entry, { state: "failed", error: error instanceof TypeError || error.name === "NotFoundError" ? "It cannot be read. A folder cannot be attached." : error.message });
    }
    entry.file = null;
    draw();
    if (chat() === id && mine(id).includes(entry)) tell(`${entry.name}: ${chipNote(entry, seesImages())[0]}`);
  }

  return {
    draw,
    add,
    // The files of this chat that can go with a message, or null while one is not ready.
    ready: () => (mine().some((file) => file.state === "loading") ? null : mine().filter((file) => file.state === "ready").map((file) => file.id)),
    // A file that failed goes too: its chip has said why.
    sent(id, ids) {
      chats.set(id, mine(id).filter((file) => file.state !== "failed" && !ids.includes(file.id)));
      draw();
    },
    fits: (count) => mine().length + count <= MAX_FILES,
    // Files that go with a message that waits leave the list, and can come back to it.
    take(id, ids) {
      const taken = mine(id).filter((file) => ids.includes(file.id));
      chats.set(id, mine(id).filter((file) => file.state !== "failed" && !taken.includes(file)));
      draw();
      return taken;
    },
    giveBack(id, files) {
      chats.set(id, [...files, ...mine(id)]);
      draw();
    },
    // The server has them no more, as after a restart.
    lost(id, ids) {
      for (const file of mine(id)) {
        if (!ids.includes(file.id)) continue;
        drop(id, file.id).catch(() => {}); // perhaps only one of them is gone
        Object.assign(file, { id: "", state: "failed", error: "Not here any more. Attach it again." });
      }
      draw();
    },
    forget: (id) => chats.delete(id),
  };
}

// Wires the ways in. A file can be dropped anywhere on the page, else the browser opens it. zone shows
// where it goes; input is the page's hidden file field.
export function listen({ page, zone, input, button, field, add, takes }) {
  let inside = 0;
  const has = (event) => [...(event.dataTransfer?.types || [])].includes("Files");
  const mark = (on) => zone.classList.toggle("dropping", on);
  page.addEventListener("dragenter", (event) => {
    if (!has(event)) return;
    inside += 1;
    mark(takes());
  });
  page.addEventListener("dragleave", (event) => {
    if (!has(event)) return;
    inside = Math.max(0, inside - 1);
    if (inside === 0) mark(false);
  });
  page.addEventListener("dragover", (event) => {
    if (!has(event)) return;
    event.preventDefault(); // else the browser leaves the page and opens the file
    event.dataTransfer.dropEffect = takes() ? "copy" : "none";
  });
  page.addEventListener("drop", (event) => {
    if (!has(event)) return;
    event.preventDefault();
    inside = 0;
    mark(false);
    if (takes()) add([...event.dataTransfer.files]);
  });
  field.addEventListener("paste", (event) => {
    const files = [...(event.clipboardData?.files || [])];
    // Text that was copied from a document can come with a picture of itself.
    if (!files.length || !takes() || event.clipboardData.getData("text/plain")) return;
    event.preventDefault();
    add(files);
  });
  button.addEventListener("click", () => input.click());
  input.addEventListener("change", () => {
    const files = [...input.files];
    input.value = ""; // the same file can be chosen again
    add(files);
  });
}
