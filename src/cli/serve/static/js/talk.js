// A conversation: listens, sends when the user has finished speaking, reads the reply aloud, and
// listens again. What Sophon asks is only ever answered on the screen, never by voice.

import { NO_MICROPHONE, hasMicrophone, plainSound, whyNot } from "./dictate.js";
import { pendingApprovals, turnResult } from "./model.js";

const PAUSE_MS = 1400; // so long a silence ends what the user says
const SPEECH_MS = 300; // less sound than this was a cough or a door
const FRESH_MS = 15_000; // a recording without speech is started again after this
const NOBODY_MS = 120_000; // the microphone does not stay on for an empty room
const DEAF_MS = 5000; // the sound thread speaks 20 times a second, unless the system stopped it
const LONGEST_MS = 280_000; // the server takes 5 minutes, and up to FRESH_MS came before the speech
const QUIET = 0.012;
const ROOM_MS = 3000; // speech has a gap in every such time, a fan has none
const LOUDEST_LIMIT = 0.08;

// Finds the start and the end of speech in the loudness of the sound. hear(loudness, ms) says
// "quiet", "speaking", "done" (send it), "noise" (throw it away) or "nobody" (end it all).
export function createEar() {
  const room = []; // [loudness, ms] of the last seconds; the quietest is how loud the room is
  let roomMs = 0;
  let loud = 0;
  let pause = 0;
  let length = 0;
  let silent = 0;
  let speaking = false;

  function again() {
    loud = pause = length = 0;
    speaking = false;
  }

  function hear(loudness, ms) {
    room.push([loudness, ms]);
    roomMs += ms;
    while (roomMs - room[0][1] >= ROOM_MS) roomMs -= room.shift()[1];
    const floor = Math.min(...room.map(([level]) => level));
    const isLoud = loudness > Math.min(LOUDEST_LIMIT, Math.max(QUIET, floor * 2.5));
    if (isLoud) {
      loud += ms;
      pause = 0;
    } else pause += ms;
    if (!speaking) {
      if (loud === 0) {
        silent += ms;
        return silent >= NOBODY_MS ? "nobody" : "quiet";
      }
      speaking = true;
    }
    length += ms;
    if (length < LONGEST_MS && pause < PAUSE_MS) return "speaking";
    const real = loud >= SPEECH_MS;
    if (real) silent = 0;
    else silent += length;
    again();
    return real ? "done" : "noise";
  }

  return { hear, again };
}

// The microphone of one conversation. heard(recording) gets what was said, nobody() ends it.
export async function openMicrophone({ heard, nobody, lost }) {
  if (!hasMicrophone()) throw new Error(NO_MICROPHONE);
  const stream = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true } });
  const ear = createEar();
  let context = null;
  let recorder = null;
  let on = false;
  let kept = 0; // milliseconds in the recorder
  let watch = 0;
  let missed = 0;

  function fresh() {
    recorder?.drop();
    const mine = new MediaRecorder(stream);
    const parts = [];
    let wanted = false;
    mine.addEventListener("dataavailable", (event) => parts.push(event.data));
    mine.addEventListener("stop", () => wanted && heard(new Blob(parts, { type: mine.mimeType })));
    mine.drop = () => mine.state !== "inactive" && mine.stop();
    mine.keep = () => {
      wanted = true;
      mine.drop();
    };
    recorder = mine;
    kept = 0;
    mine.start();
  }

  function listen() {
    rest();
    for (const track of stream.getTracks()) track.enabled = true;
    context.resume?.();
    ear.again();
    fresh();
    on = true;
    missed = 0;
    watch = setInterval(() => {
      missed += 1; // step() sets it back
      if (missed === 2) context.resume?.();
      else if (missed > 2) lost(); // else the microphone stays on, and nothing ends it
    }, DEAF_MS);
  }

  function step(loudness, ms) {
    if (!on) return;
    missed = 0;
    kept += ms;
    const heardNow = ear.hear(loudness, ms);
    if (heardNow === "done") {
      const done = recorder;
      recorder = null;
      rest();
      done.keep();
    } else if (heardNow === "nobody") nobody();
    else if (heardNow === "noise" || (heardNow === "quiet" && kept > FRESH_MS)) fresh();
  }

  // Hears nothing until listen, above all not Sophon's own voice.
  function rest() {
    on = false;
    clearInterval(watch);
    recorder?.drop();
    recorder = null;
    for (const track of stream.getTracks()) track.enabled = false;
  }

  function close() {
    rest();
    for (const track of stream.getTracks()) track.stop(); // the light goes off
    context?.close();
  }

  try {
    context = new AudioContext();
    await context.audioWorklet.addModule("/js/loudness.js");
    const meter = new AudioWorkletNode(context, "loudness");
    meter.port.onmessage = ({ data }) => step(...data);
    context.createMediaStreamSource(stream).connect(meter);
    meter.connect(context.destination); // it gives no sound, but only what is connected runs
  } catch (error) {
    close();
    throw error;
  }
  for (const track of stream.getTracks()) track.addEventListener?.("ended", lost); // unplugged
  return { listen, rest, close };
}

const FAILED = new Set(["error", "overflow", "malformed-call", "closed", "none"]);
const POLLS = 4; // so often the server must say that nothing runs, 5 seconds apart: a lost connection comes back sooner
const WORDS = { opening: "Opening the microphone", listening: "Listening", writing: "Writing down", working: "Sophon works", asking: "Answer on the screen", reading: "Reading aloud" };

// ready() asks for the speech model, write(sound) gives the words, send(text) says if it was sent,
// read(item) resolves when the reply was read or stopped.
export function createTalk({ button, label, ready, write, send, read, stopReading, running, report, tell, sound = plainSound, open = openMicrophone }) {
  let state = "off";
  let microphone = null;
  let idle = 0;
  let stopping = false; // the user stopped the reply
  let run = 0; // what an ended conversation still brings is ignored

  function show(next) {
    state = next;
    idle = 0;
    stopping = false;
    const on = state !== "off";
    button.classList.toggle("on", on);
    button.setAttribute("aria-pressed", String(on));
    button.title = on ? "End the conversation" : "Talk with Sophon";
    button.setAttribute("aria-label", button.title);
    label.hidden = !on;
    label.textContent = WORDS[state] || "";
    if (on) tell(WORDS[state]);
  }

  function end(why = "") {
    if (state === "off") return false;
    run += 1;
    microphone?.close();
    microphone = null;
    const wasReading = state === "reading";
    show("off");
    if (wasReading) stopReading();
    tell("The conversation has ended");
    if (why) report(why);
    return true;
  }

  function listen() {
    if (running()) return show("working"); // a message that was typed meanwhile
    show("listening");
    microphone.listen();
  }

  async function heard(recording) {
    if (state !== "listening") return; // it ended, or a typed message came first
    const mine = run;
    show("writing");
    try {
      const text = await write(await sound(recording));
      if (mine !== run) return;
      if (!text) return listen();
      show("working");
      const sent = await send(text);
      if (mine === run && !sent) end();
    } catch (error) {
      if (mine === run) end(whyNot(error));
    }
  }

  async function press() {
    if (state !== "off") return end();
    const mine = (run += 1);
    show("opening");
    try {
      if (!(await ready())) {
        if (mine === run) end();
        return;
      }
      const opened = await open({ heard, nobody: () => end("The conversation ended because nobody spoke for 2 minutes."), lost: () => end("The microphone stopped.") });
      if (mine !== run) return opened.close();
      microphone = opened;
      listen();
    } catch (error) {
      if (mine === run) end(whyNot(error));
    }
  }

  // What happens in the chat: a turn began, Sophon asks something, or the turn is over.
  function began() {
    if (state !== "listening") return;
    microphone.rest();
    show("working");
  }

  function asks(open) {
    if (open && state === "working") show("asking");
    else if (!open && state === "asking") show("working");
  }

  async function over(item) {
    if (state !== "working" && state !== "asking") return;
    if (stopping) return listen(); // a turn without tools does not say that it was stopped
    if (FAILED.has(item.status)) return end(); // the chat says what went wrong
    if (item.status === "cancelled" || !item.answer) return listen();
    const mine = run;
    show("reading");
    await read(item);
    if (mine === run) listen();
  }

  // One new event of the chat, after it was put into the view.
  function follow(view, type) {
    if (view.running) {
      began();
      asks(pendingApprovals(view).length > 0);
    } else if (type === "turn.end") over(turnResult(view));
  }

  // What the server says every few seconds. A message that a hook blocked gets no turn at all.
  function polled(busy) {
    if (state !== "working") return;
    idle = busy ? 0 : idle + 1;
    if (idle >= POLLS) end("The conversation ended because no reply came.");
  }

  function stopped() {
    stopping = state === "working" || state === "asking";
  }

  // Esc: stops the reading, else ends the conversation. True when it was for the conversation.
  function escape() {
    if (state === "reading") {
      stopReading();
      return true;
    }
    return end();
  }

  show("off");
  button.addEventListener("click", press);
  return { press, end, follow, polled, stopped, escape };
}
