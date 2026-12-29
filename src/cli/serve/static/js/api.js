// The local server's API. The token comes from the link's fragment and goes out only as a header.
// The event stream uses fetch, not EventSource, because EventSource cannot send a header.

const TOKEN_HEADER = "X-Sophon-Token";
const RECONNECT_MAX_MS = 8000;

let token = "";

export class ApiError extends Error {
  constructor(status, message) {
    super(message);
    this.status = status;
  }
}

// Reads the token from the fragment and removes the fragment from the address bar.
export function takeTokenFromLink() {
  const params = new URLSearchParams(location.hash.replace(/^#/, ""));
  token = params.get("token") || "";
  if (token) {
    history.replaceState(null, "", location.pathname + location.search);
  }
  return token !== "";
}

// body: what to send as JSON, or a Blob, whose bytes go as they are.
export async function api(method, path, body) {
  const headers = { [TOKEN_HEADER]: token };
  const init = { method, headers, cache: "no-store" };
  if (body instanceof Blob) {
    headers["Content-Type"] = "application/octet-stream";
    init.body = body;
  } else if (body !== undefined) {
    headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(body);
  }
  const response = await fetch(path, init);
  let data = {};
  try {
    data = await response.json();
  } catch (error) {
    if (!(error instanceof SyntaxError)) throw error;
  }
  if (!response.ok) {
    throw new ApiError(response.status, data.error || response.statusText || "request failed");
  }
  return data;
}

// Parses one SSE frame (the text between two blank lines). Returns null for comments and bad data.
export function parseFrame(raw) {
  const frame = { event: "message", id: null, data: "" };
  for (const line of raw.split("\n")) {
    if (line === "" || line.startsWith(":")) continue;
    const colon = line.indexOf(":");
    const field = colon === -1 ? line : line.slice(0, colon);
    const value = colon === -1 ? "" : line.slice(colon + 1).replace(/^ /, "");
    if (field === "event") frame.event = value;
    else if (field === "id") frame.id = value;
    else if (field === "data") frame.data += (frame.data ? "\n" : "") + value;
  }
  if (!frame.data) return null;
  try {
    frame.data = JSON.parse(frame.data);
  } catch (error) {
    if (error instanceof SyntaxError) return null;
    throw error;
  }
  return frame;
}

// Opens a session's event stream from sequence number `after`. Reconnects with Last-Event-ID.
// onEvent(frame) gets each parsed frame; onState("live" | "reconnecting" | "closed") reports status.
export function openEventStream(sessionId, after, onEvent, onState) {
  const controller = new AbortController();
  let lastId = after;
  let stopped = false;

  async function run() {
    let attempt = 0;
    while (!stopped) {
      try {
        const response = await fetch(`/api/sessions/${encodeURIComponent(sessionId)}/events?after=${lastId}`, {
          headers: { [TOKEN_HEADER]: token, "Last-Event-ID": String(lastId) },
          cache: "no-store",
          signal: controller.signal,
        });
        if (!response.ok || !response.body) {
          throw new ApiError(response.status, "stream refused");
        }
        attempt = 0;
        onState("live");
        await readFrames(response.body, (frame) => {
          if (frame.id !== null) lastId = Number(frame.id);
          onEvent(frame);
        });
      } catch (error) {
        if (stopped || error.name === "AbortError") return;
        if (error instanceof ApiError && error.status === 401) {
          onState("closed");
          return;
        }
      }
      if (stopped) return;
      onState("reconnecting");
      attempt += 1;
      await sleep(Math.min(RECONNECT_MAX_MS, 500 * 2 ** attempt));
    }
  }

  run();
  return {
    close() {
      stopped = true;
      controller.abort();
      onState("closed");
    },
  };
}

async function readFrames(body, onFrame) {
  const reader = body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) return;
    buffer += decoder.decode(value, { stream: true });
    let end = buffer.indexOf("\n\n");
    while (end !== -1) {
      const frame = parseFrame(buffer.slice(0, end));
      buffer = buffer.slice(end + 2);
      if (frame) onFrame(frame);
      end = buffer.indexOf("\n\n");
    }
  }
}

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}
