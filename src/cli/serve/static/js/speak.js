// Reads a reply aloud with the voices of this computer. Voices that work over the internet are
// never used: the text would leave the computer.

import { parseBlocks, parseInline } from "./markdown.js";
import { el } from "./render.js";

const MAX_PIECE = 220; // Chrome goes silent in the middle of long pieces
const PAUSE_MS = 150; // right after a stop, Safari's engine sometimes swallows the next piece
const VOICES_MS = 1500; // Chrome lists its voices only after the first question
// Words that are common in one of the two and are no words of the neighbours: "is" and "in" are Dutch too.
const COMMON = {
  de: "das und ist nicht eine ich wir sie mit für auf von dem auch kann wird sind im oder wenn nur noch nein bitte",
  en: "the and not you they it with that this also how can are if only here have your what there from yes please done",
};
// These the neighbours have too, so they count only for somebody who reads German or English.
const SHARED = { de: "der die den ein es zu in ja hier wie was fertig", en: "is a an in of to for on we i was" };
const NAMES = { de: "German", en: "English" };
// Jokes and robots among the Mac's voices.
const ODD = /^(albert|bad news|bahh|bells|boing|bubbles|cellos|deranged|fred|good news|hysterical|jester|junior|kathy|organ|princess|ralph|superstar|trinoids|whisper|wobble|zarvox)\b|eloquence|^(eddy|flo|grandma|grandpa|reed|rocko|sandy|shelley)\b/i;

function plain(text) {
  const inner = (piece) => {
    if (piece.type === "code") return piece.text; // 2**10 is no formatting
    return ["bold", "italic"].includes(piece.type) && piece.text !== text ? plain(piece.text) : piece.text.replace(/\*\*|~~|`/g, "");
  };
  return parseInline(text).map(inner).join("");
}

function siteOf(url) {
  let end = url.length;
  while (`.,;:!?'"*_`.includes(url[end - 1])) end -= 1; // the rest belongs to the sentence
  return url.slice(0, end).replace(/^https?:\/\/(?:www\.)?/, "").split(/[/?#]/)[0] + url.slice(end);
}

function said(text) {
  return plain(text)
    .replace(/https?:\/\/[^\s<>()（）。，、；：！？]+/g, siteOf)
    .replace(/(?<=[\p{L}\p{N}])_+(?=[\p{L}\p{N}])/gu, " ")
    .replace(/[\p{Extended_Pictographic}\p{Emoji_Modifier}\p{Regional_Indicator}\u200D\uFE0F]/gu, " ")
    .replace(/\s+/g, " ")
    .trim();
}

function textsOf(text, depth = 0) {
  return parseBlocks(text).flatMap((block) => {
    if (block.type === "list") return block.items.map((item) => item.text);
    if (block.type === "table") return [block.head, ...block.rows].map((row) => row.filter(Boolean).join(", "));
    if (block.type === "quote" && depth < 5) return textsOf(block.text, depth + 1);
    return ["paragraph", "quote", "heading"].includes(block.type) ? [block.text] : [];
  });
}

// What is read of a reply, in pieces: sentences, list items, rows. Code is left out.
export function pieces(text) {
  return textsOf(text).flatMap((part) => cut(said(part))).filter((part) => /[\p{L}\p{N}]/u.test(part));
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
  const home = fallback.toLowerCase().split("-")[0];
  const near = home in SHARED;
  const count = (code) => {
    const common = new Set(`${COMMON[code]} ${near ? SHARED[code] : ""}`.split(" "));
    return words.filter((word) => common.has(word)).length;
  };
  const [de, en] = [count("de") + ((near ? /[äöüß]/i : /ß/).test(text) ? 1 : 0), count("en")];
  if (de === en) return home;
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
export function createReader({ report, allowed = () => true, speech = globalThis.speechSynthesis, language = navigator.language || "en" }) {
  let run = 0; // answers of an older one are ignored
  let reading = null; // the key of the reply that is read
  let shown = null; // its button
  let settle = null; // answers the read() that is under way
  let kept = []; // Safari's engine forgets a piece nobody holds, and then never says that it ended

  function draw(node, on) {
    node.textContent = on ? "Stop reading" : "Read aloud";
  }

  function stop() {
    if (reading === null) return false;
    run += 1;
    reading = null;
    kept = [];
    settle?.(false); // Safari's engine reports the stop before cancel() returns, others later or never
    settle = null;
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
    if (!speech) {
      report("This browser cannot read aloud.");
      return false;
    }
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
      settle = resolve;
      kept = parts.map((part, i) => {
        const piece = new SpeechSynthesisUtterance(part);
        piece.voice = voice;
        piece.lang = voice.lang;
        const over = (done) => {
          if (mine !== run) return;
          resolve(done);
          stop();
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
      else if (allowed()) read(text, key, node);
    });
    return node;
  }

  return { button: speech ? button : null, read, stop };
}
