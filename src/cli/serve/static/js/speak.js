// Reads a reply aloud with the voices of this computer. Voices that work over the internet are
// never used: the text would leave the computer.

import { parseBlocks, parseInline } from "./markdown.js";
import { el } from "./render.js";

const MAX_PIECE = 220; // Chrome goes silent in the middle of long pieces
const PAUSE_MS = 150; // right after a stop, Safari's engine sometimes swallows the next piece
const VOICES_MS = 1500; // Chrome lists its voices only after the first question
const COMMON = {
  de: "der die das und ist nicht ein eine ich du wir sie es mit für auf von zu den dem auch wie kann wird sind im oder wenn nur noch hier",
  en: "the and is not a an i you we they it with for on of to that this also how can will are in or if only here be have",
};
const NAMES = { de: "German", en: "English" };
// Jokes and robots among the Mac's voices.
const ODD = /^(albert|bad news|bahh|bells|boing|bubbles|cellos|deranged|fred|good news|hysterical|jester|junior|kathy|organ|princess|ralph|superstar|trinoids|whisper|wobble|zarvox)\b|eloquence|^(eddy|flo|grandma|grandpa|reed|rocko|sandy|shelley)\b/i;

function said(text) {
  return parseInline(text)
    .map((piece) => piece.text)
    .join("")
    .replace(/https?:\/\/(?:www\.)?([^\s/?#)]+)\S*/g, "$1")
    .replace(/[*_~`#|<>]+/g, " ")
    .replace(/\p{Extended_Pictographic}\uFE0F?/gu, " ")
    .replace(/\s+/g, " ")
    .trim();
}

// What is read of a reply, in pieces: sentences, list items, rows. Code is left out.
export function pieces(text) {
  const parts = [];
  for (const block of parseBlocks(text)) {
    if (block.type === "list") parts.push(...block.items.map((item) => item.text));
    else if (block.type === "table") parts.push(...[block.head, ...block.rows].map((row) => row.filter(Boolean).join(", ")));
    else if (block.type === "paragraph" || block.type === "quote" || block.type === "heading") parts.push(block.text);
  }
  return parts.flatMap((part) => cut(said(part))).filter((part) => /[\p{L}\p{N}]/u.test(part));
}

function cut(text) {
  const out = [];
  for (const sentence of text.split(/(?<=[.!?…:;]["”“»)]?)\s+(?=\S)/u)) {
    let rest = sentence;
    while (rest.length > MAX_PIECE) {
      const comma = rest.lastIndexOf(", ", MAX_PIECE - 1) + 1;
      const space = rest.lastIndexOf(" ", MAX_PIECE);
      const at = comma > MAX_PIECE / 3 ? comma : space > 0 ? space : MAX_PIECE;
      out.push(rest.slice(0, at).trim());
      rest = rest.slice(at).trim();
    }
    // Short sentences go together, so that "z. B." makes no pause.
    if (out.length && out.at(-1).length + rest.length < MAX_PIECE / 2) out[out.length - 1] += ` ${rest}`;
    else out.push(rest);
  }
  return out;
}

// "de" or "en" by the words that are in every text, else what the computer is set to.
export function languageOf(text, fallback = "en") {
  const words = text.toLowerCase().match(/\p{L}+/gu) || [];
  const count = (code) => {
    const common = new Set(COMMON[code].split(" "));
    return words.filter((word) => common.has(word)).length;
  };
  const [de, en] = [count("de") + (/[äöüß]/i.test(text) ? 1 : 0), count("en")];
  if (de === en) return fallback.toLowerCase().split("-")[0];
  return de > en ? "de" : "en";
}

// The best voice on this computer for a language, or null.
export function pickVoice(voices, language, region = "") {
  const rank = (voice) => {
    const name = `${voice.name} ${voice.voiceURI}`.toLowerCase();
    let points = /premium/.test(name) ? 80 : /enhanced|erweitert/.test(name) ? 60 : 0;
    if (ODD.test(voice.name) || /eloquence/.test(name)) points -= 100;
    if (/super-compact/.test(name)) points -= 10;
    if (tag(voice) === region.toLowerCase()) points += 8;
    else if (tag(voice) === { de: "de-de", en: "en-us" }[language]) points += 4;
    if (voice.default) points += 2;
    return points;
  };
  const fits = voices.filter((voice) => voice.localService && tag(voice).split("-")[0] === language);
  return fits.sort((a, b) => rank(b) - rank(a))[0] || null;
}

function tag(voice) {
  return voice.lang.toLowerCase().replace("_", "-");
}

// One reader for the page: a second reply takes the place of the first.
export function createReader({ report, speech = globalThis.speechSynthesis, language = navigator.language || "en" }) {
  let run = 0; // answers of an older one are ignored
  let reading = null; // the key of the reply that is read
  let shown = null; // its button
  let kept = []; // Safari's engine forgets a piece nobody holds, and then never says that it ended

  function draw(node, on) {
    node.textContent = on ? "Stop reading" : "Read aloud";
  }

  function stop() {
    if (reading === null) return false;
    run += 1;
    reading = null;
    kept = [];
    speech.cancel();
    if (shown) draw(shown, false);
    shown = null;
    return true;
  }

  async function voices() {
    if (speech.getVoices().length === 0) {
      await new Promise((resolve) => {
        const timer = setTimeout(resolve, VOICES_MS);
        speech.addEventListener?.("voiceschanged", () => {
          clearTimeout(timer);
          resolve();
        }, { once: true });
      });
    }
    return speech.getVoices();
  }

  // Resolves true once all of it was read, false when it was stopped or could not be read.
  async function read(text, key, node = null) {
    const stopped = stop();
    const parts = pieces(text);
    if (parts.length === 0) {
      report("There is nothing to read aloud here, only code.");
      return false;
    }
    const mine = (run += 1);
    reading = key;
    shown = node;
    if (node) draw(node, true);
    const code = languageOf(parts.join(" "), language);
    const voice = pickVoice(await voices(), code, language);
    if (stopped) await new Promise((resolve) => setTimeout(resolve, PAUSE_MS));
    if (mine !== run) return false;
    if (!voice) {
      stop();
      report(`This computer has no voice for ${NAMES[code] || `the language "${code}"`}. On a Mac, add one under System Settings, Accessibility.`);
      return false;
    }
    return new Promise((resolve) => {
      kept = parts.map((part, i) => {
        const piece = new SpeechSynthesisUtterance(part);
        piece.voice = voice;
        piece.lang = voice.lang;
        const over = (done) => {
          if (mine !== run) return resolve(false);
          stop();
          resolve(done);
        };
        if (i === parts.length - 1) piece.addEventListener("end", () => over(true));
        piece.addEventListener("error", () => {
          if (mine === run) report("Reading aloud did not work.");
          over(false);
        });
        return piece;
      });
      for (const piece of kept) speech.speak(piece);
    });
  }

  // The button below a reply. A new one for the same reply, after it was drawn again, goes on from the old.
  function button(text, key) {
    const node = el("button", "link-button", "");
    node.type = "button";
    draw(node, reading === key);
    if (reading === key) shown = node;
    node.addEventListener("click", () => {
      if (reading === key) stop();
      else read(text, key, node);
    });
    return node;
  }

  return { button: speech ? button : null, read, stop };
}
