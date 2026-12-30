// Checks reading a reply aloud: what is read, the language and voice, stopping, a second reply.
import assert from "node:assert/strict";
import { fakePage, settle } from "./fake_page.mjs";

fakePage();
const { createReader, languageOf, pickVoice, pieces } = await import("../../src/cli/serve/static/js/speak.js");
const { renderTranscript } = await import("../../src/cli/serve/static/js/render.js");

// Signs are not read, code is left out.
assert.deepEqual(pieces("# Trees\n\nThey are **tall** and `old`, see [this](https://a.example/x).\n\n```py\nprint(1)\n```\n\n- one\n- two\n\n| a | b |\n|---|---|\n| 1 |  |\n\n---\n"),
  ["Trees", "They are tall and old, see this.", "one", "two", "a, b", "1"]);
assert.deepEqual(pieces("Look at https://www.example.org/a/b?c=1 now 🎉 ok_then"), ["Look at example.org now ok then"]);
assert.deepEqual(pieces("See https://a.org/b. Then https://c.org/x, too."), ["See a.org. Then c.org, too."]);
assert.deepEqual(pieces("请看https://a.cn/x。然后重启。"), ["请看a.cn。然后重启。"]);
assert.deepEqual(pieces("`2**10` is **not** 210."), ["2**10 is not 210."]);
assert.deepEqual(pieces("If x < 5, use C# or 3 * 4 = 12."), ["If x < 5, use C# or 3 * 4 = 12."]);
assert.deepEqual(pieces("**[this](https://a.example/x)** 👍🏽 🇩🇪 👩‍💻"), ["this"]);
assert.deepEqual(pieces("> Quoted.\n>\n> ```py\n> secret()\n> ```"), ["Quoted."]);
assert.equal(pieces(`${">".repeat(20_000)} deep`).length > 0, true);
assert.deepEqual(pieces("```\nx\n```"), []);
assert.deepEqual(pieces("🎉\n\n..."), []);
assert.deepEqual(pieces("Das ist z. B. gut. Ja."), ["Das ist z. B. gut. Ja."], "no pause at an abbreviation");
for (const text of ["word ".repeat(200), "x".repeat(1000), "a, ".repeat(400), "Satz eins ist hier. ".repeat(60)]) {
  const made = pieces(text);
  assert.ok(made.every((part) => part.length > 0 && part.length <= 220), "Chrome goes silent in long pieces");
  assert.equal(made.join("").replace(/\s/g, ""), text.replace(/\s/g, ""), "nothing is lost");
}

assert.equal(languageOf("Der Baum ist hoch und die Blätter sind grün.", "en-US"), "de");
assert.equal(languageOf("The tree is tall and the leaves are green.", "de-DE"), "en");
for (const home of ["en-US", "de-DE"]) {
  for (const text of ["Fertig. Der Test läuft.", "Es ist hier.", "Ja, die Datei liegt im Ordner src."]) assert.equal(languageOf(text, home), "de", text);
  for (const text of ["It is in src.", "This is a test.", "Paris is a city in France."]) assert.equal(languageOf(text, home), "en", text);
}
assert.equal(languageOf("Python 3.12", "de-DE"), "de");
for (const [text, code] of [["On a trouvé un bon restaurant", "fr"], ["Voy a la casa, es de mi padre", "es"], ["Dit is een test in het huis", "nl"], ["Wie is er hier? Ja, ik ben er.", "nl"], ["Der er en hund i huset", "da"]]) assert.equal(languageOf(text, code), code);

const voice = (name, lang, more = {}) => ({ name, lang, voiceURI: name, localService: true, default: false, ...more });
const samantha = voice("Samantha", "en-US", { default: true });
const anna = voice("Anna", "de-DE");
const all = [voice("Google Deutsch", "de-DE", { localService: false }), voice("Albert", "en-US"), voice("Daniel", "en-GB"), voice("Eddy (German (Germany))", "de-DE"), samantha, anna];
assert.equal(pickVoice(all, "de"), anna);
assert.equal(pickVoice(all, "en"), samantha);
assert.equal(pickVoice(all, "en", "en-GB").name, "Daniel");
assert.equal(pickVoice([all[0]], "de"), null, "a voice on the internet is never used");
const better = voice("Anna", "de_DE", { voiceURI: "com.apple.voice.premium.de-DE.Anna" });
assert.equal(pickVoice([anna, better], "de"), better);
assert.equal(pickVoice([voice("Zarvox", "en-US")], "en").name, "Zarvox", "better than none");

globalThis.SpeechSynthesisUtterance = class {
  constructor(text) { this.text = text; this.on = {}; }
  addEventListener(type, run) { this.on[type] = run; }
};
const spoken = [];
let list = all;
let stops = 0;
let may = true;
const speech = { getVoices: () => list, speak: (piece) => spoken.push(piece), cancel() { stops += 1; spoken.at(-1)?.on.error(); /* as Safari's engine does */ }, addEventListener(type, run) { this.came = run; } };
const told = [];
const reader = createReader({ report: (text) => told.push(text), allowed: () => may, speech, language: "en-US" });
const press = async (node) => { node["on click"](); await settle(); };

assert.equal(reader.stop(), false, "Esc has another meaning then");
const first = reader.button("Der erste Satz ist da.\n\nDas ist der zweite.", 1);
assert.equal(first.textContent, "Read aloud");
await press(first);
assert.equal(first.textContent, "Stop reading");
assert.deepEqual(spoken.map((piece) => [piece.voice.name, piece.lang, piece.text]), [["Anna", "de-DE", "Der erste Satz ist da."], ["Anna", "de-DE", "Das ist der zweite."]]);

spoken[0].on.end?.();
assert.equal(first.textContent, "Stop reading", "a sentence is not the whole reply");

// Another reply takes its place; what the first one still says changes nothing.
const second = reader.button("The second one is this.", 2);
await press(second);
assert.equal(spoken.length, 2, "not right after the stop");
await new Promise((resolve) => setTimeout(resolve, 200));
assert.equal(spoken.length, 3);
assert.deepEqual([first.textContent, second.textContent, stops], ["Read aloud", "Stop reading", 1]);
spoken[1].on.end();
spoken[0].on.error();
assert.deepEqual([second.textContent, told.length], ["Stop reading", 0]);

// The reply is drawn again while it is read.
const again = reader.button("The second one is this.", 2);
assert.equal(again.textContent, "Stop reading");
spoken[2].on.end();
assert.equal(again.textContent, "Read aloud");
await press(again);
await press(again);
assert.deepEqual([again.textContent, spoken.length, stops], ["Read aloud", 4, 3], "a second click stops");

await press(again);
spoken.at(-1).on.error();
assert.deepEqual([again.textContent, told.pop()], ["Read aloud", "Reading aloud did not work."]);

may = false;
const before = spoken.length;
await press(again);
assert.deepEqual([again.textContent, spoken.length], ["Read aloud", before], "not while the microphone is on");
may = true;

const reading = reader.read("One is here.\n\nTwo is here.", 3);
await settle();
spoken.at(-1).on.end();
assert.equal(await reading, true);
const cut = reader.read("One is here.", 4);
await settle();
assert.equal(reader.stop(), true);
spoken.at(-1).on.error();
assert.equal(await cut, false);

let count = spoken.length;
assert.equal(await reader.read("```\ncode\n```", 5), false);
assert.match(told.pop(), /only code/);
list = [samantha];
assert.equal(await reader.read("Der Baum ist hoch und grün.", 6), false);
assert.match(told.pop(), /no voice for German/);
assert.equal(reader.stop(), false);

// Chrome lists its voices late. Stopped meanwhile, nothing is read.
list = [];
const late = reader.read("The tree is tall.", 7);
await settle();
list = all;
speech.came();
await settle();
assert.equal(spoken.length, (count += 1));
reader.stop();
spoken.at(-1).on.error();
await late;
list = [];
const never = reader.read("The tree is tall.", 8);
reader.stop();
list = all;
speech.came();
assert.deepEqual([await never, spoken.length], [false, count]);
const mute = createReader({ report: (text) => told.push(text), speech: null });
assert.deepEqual([mute.button, mute.stop(), await mute.read("Hi there.", 1), told.pop()], [null, false, false, "This browser cannot read aloud."]);

// The button stands below a finished reply, and only where something can speak.
const plain = document.createElement;
document.createElement = (tag) => Object.assign(plain(tag), { dataset: {} });
document.createTextNode = (text) => Object.assign(plain("#text"), { text });
const container = Object.assign(document.createElement("div"), { insertBefore(item) { this.children.push(item); }, scrollHeight: 0, scrollTop: 0 });
const view = { id: "c", items: [{ kind: "assistant", id: 1, text: "Yes." }, { kind: "end", id: 2, status: "completed" }] };
const drawn = (handlers) => {
  container.children = [];
  renderTranscript(container, view, handlers);
  return container.children[1].children.map((item) => item.textContent);
};
assert.deepEqual(drawn({ readButton: reader.button }), ["Copy", "Read aloud"]);
assert.deepEqual(drawn({ readButton: null }), ["Copy"]);
