// The microphone button: records, has the speech model write it down, and puts the words where the
// caret is. Nothing is sent to the chat by itself.

import { el } from "./render.js";

const RATE = 16000;
const MAX_MS = 300_000;
const POLL_MS = 1000;

// Where the words go: between the text before and after the caret, with the spaces they need.
export function insertAt(text, start, end, words) {
  const before = text.slice(0, start);
  const after = text.slice(end);
  const put = (before && !/\s$/.test(before) ? " " : "") + words + (after && !/^[\s.,;:!?)]/.test(after) ? " " : "");
  return { text: before + put + after, caret: before.length + put.length };
}

export function clock(ms) {
  const seconds = Math.floor(ms / 1000);
  return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;
}

// 16-bit samples, as the server wants them. A window in the background may stop too late: the server
// would refuse all of it.
export function toPcm(recorded) {
  const samples = recorded.subarray(0, (MAX_MS / 1000) * RATE);
  const out = new DataView(new ArrayBuffer(samples.length * 2));
  samples.forEach((value, i) => out.setInt16(i * 2, Math.round(Math.max(-1, Math.min(1, value)) * 32767), true));
  return new Blob([out.buffer]);
}

// The browser's own recording format, turned into plain sound with one channel.
export async function plainSound(recording) {
  const reader = new OfflineAudioContext(1, 1, RATE);
  const sound = await reader.decodeAudioData(await recording.arrayBuffer());
  const mixer = new OfflineAudioContext(1, Math.max(1, Math.ceil(sound.duration * RATE)), RATE);
  const source = mixer.createBufferSource();
  source.buffer = sound;
  source.connect(mixer.destination);
  source.start();
  return toPcm((await mixer.startRendering()).getChannelData(0));
}

export const NO_MICROPHONE = "This window has no access to a microphone. Open Sophon in a browser with sophon-cli serve, or install the app again with sophon-cli app --install.";

export function hasMicrophone() {
  return Boolean(navigator.mediaDevices?.getUserMedia) && typeof MediaRecorder !== "undefined";
}

export function whyNot(error) {
  if (error?.name === "NotAllowedError") return "Sophon may not use the microphone. Allow it in the browser, or on a Mac under System Settings, Privacy & Security, Microphone.";
  if (error?.name === "NotFoundError") return "No microphone was found.";
  if (error?.name === "NotReadableError") return "The microphone is in use by another program or switched off.";
  return error?.message || "The recording did not work.";
}

// ask(path, body) talks to the server, field is the message box, changed() is told when its text did.
export function createDictation({ button, time, dialog, field, ask, starting = () => {}, changed, report, tell, sound = plainSound }) {
  let state = "idle"; // idle, asking, recording, writing, failed
  let unwritten = null; // a recording that could not be written down, for a second try
  let recorder = null;
  let attempt = 0;
  let started = 0;
  let ticks = 0;
  let poll = 0;

  function show(next) {
    state = next;
    button.classList.toggle("recording", state === "recording");
    button.classList.toggle("busy", state === "writing");
    button.classList.toggle("failed", state === "failed");
    button.disabled = state === "asking" || state === "writing";
    const words = { idle: "Dictate", asking: "Dictate", recording: "Stop and write it down", writing: "Writing down", failed: "Try the same recording again" }[state];
    button.setAttribute("aria-label", words);
    button.title = state === "recording" || state === "failed" ? `${words}. Esc throws the recording away.` : words;
    time.hidden = state === "idle" || state === "asking";
    time.textContent = { writing: "Writing down", failed: "Try again" }[state] || clock(0);
  }

  function finish(stream) {
    clearInterval(ticks);
    for (const track of stream?.getTracks() || []) track.stop(); // the light goes off
  }

  async function record() {
    if (!hasMicrophone()) return report(NO_MICROPHONE);
    const mine = (attempt += 1);
    show("asking");
    starting();
    let stream = null;
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true } });
      if (mine !== attempt) return finish(stream); // thrown away before the browser's question was answered
      const made = new MediaRecorder(stream);
      const parts = [];
      let kept = true;
      made.addEventListener("dataavailable", (event) => parts.push(event.data));
      made.addEventListener("stop", () => {
        finish(stream);
        if (kept) write(new Blob(parts, { type: made.mimeType }));
        else show("idle");
      });
      made.drop = () => {
        kept = false;
        made.stop();
      };
      recorder = made;
      made.start();
    } catch (error) {
      finish(stream);
      if (mine !== attempt) return;
      show("idle");
      report(whyNot(error));
      return;
    }
    ask("", { do: "prepare" }).catch(() => {}); // else it loads after the recording
    started = Date.now();
    show("recording");
    tell("Recording");
    ticks = setInterval(() => {
      time.textContent = clock(Date.now() - started);
      if (Date.now() - started >= MAX_MS) stop();
    }, 250);
  }

  function stop() {
    if (state !== "recording" || recorder.state === "inactive") return;
    show("writing");
    recorder.stop();
  }

  async function write(recording) {
    const second = unwritten !== null;
    unwritten = null;
    let next = "idle";
    show("writing");
    try {
      const { text } = await ask("/audio", await sound(recording));
      if (text) {
        const put = insertAt(field.value, field.selectionStart, field.selectionEnd, text);
        field.value = put.text;
        field.setSelectionRange(put.caret, put.caret);
        changed();
        tell("Written down");
      } else report("Nothing was heard. Check the microphone and speak closer to it.");
    } catch (error) {
      if (second) report(`${whyNot(error).replace(/[^.!?]$/, "$&.")} The recording is gone.`);
      else {
        next = "failed";
        unwritten = recording;
        report(`${whyNot(error).replace(/[^.!?]$/, "$&.")} Click the microphone to try the same recording again. Esc throws it away.`);
      }
    }
    show(next);
    field.focus();
  }

  // The question before the first download, and how far it is.
  function draw(model) {
    const close = el("button", "btn", model.state === "loading" ? "Go on in the background" : "Not now");
    close.type = "button";
    close.addEventListener("click", () => dialog.close());
    const row = el("div", "actions");
    const said = [el("h2", "", "Dictate"), el("p", "", `Sophon needs a speech model for this, once: ${(model.size / 1e9).toFixed(1)} GB from Hugging Face. It runs on this computer. What you say does not leave it and is not saved.`)];
    if (model.state === "loading") {
      const bar = el("progress", "");
      bar.max = model.size;
      bar.value = model.done;
      bar.setAttribute("aria-label", "Download");
      said.push(bar, el("p", "muted", `${(model.done / 1e9).toFixed(2)} of ${(model.size / 1e9).toFixed(2)} GB`));
      row.append(close);
    } else {
      if (model.error) said.push(el("p", "bad", model.error));
      const yes = el("button", "btn primary", model.error ? "Try again" : "Download");
      yes.type = "button";
      yes.addEventListener("click", async () => {
        yes.disabled = true;
        try {
          follow(await ask("", { do: "download" }));
        } catch (error) {
          dialog.close();
          report(whyNot(error));
        }
      });
      row.append(yes, close);
    }
    dialog.replaceChildren(...said, row);
  }

  function follow(model) {
    clearTimeout(poll);
    if (model.state === "ready") {
      if (dialog.open) dialog.close();
      report("The speech model is here. Click the microphone and speak.");
      return;
    }
    if (dialog.open || model.state === "loading") draw(model);
    else if (model.error) report(model.error);
    if (model.state !== "loading") return;
    poll = setTimeout(() => ask("").then(follow, () => follow(model)), POLL_MS);
  }

  // True when the speech model is here; else the dialog asks for the download.
  async function ready() {
    const model = await ask("");
    if (model.state === "ready") return true;
    draw(model);
    dialog.showModal();
    if (model.state === "loading") follow(model);
    return false;
  }

  async function press() {
    if (state === "recording") return stop();
    if (state === "failed") return write(unwritten);
    if (state !== "idle") return;
    const mine = (attempt += 1);
    let here = false;
    show("asking");
    try {
      here = await ready();
    } catch (error) {
      report(whyNot(error));
    }
    if (mine !== attempt) return;
    show("idle");
    if (here) await record();
  }

  // Esc while recording, or after it could not be written down: true when it was for the recording.
  function drop() {
    if (state === "failed" || state === "asking") {
      attempt += 1;
      unwritten = null;
      show("idle");
      tell("Recording thrown away");
      return true;
    }
    if (state !== "recording") return false;
    if (recorder.state !== "inactive") recorder.drop();
    tell("Recording thrown away");
    return true;
  }

  show("idle");
  button.addEventListener("click", press);
  return { press, drop, ready, recording: () => state === "recording" || state === "asking" };
}
