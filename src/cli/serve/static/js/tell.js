// Tells the user, while another window is in front, that a reply is ready or that a chat waits for
// an answer. It names the chat and shows nothing of the reply: others may see the screen.

// away() says whether the user looks elsewhere. holds(id): the chat goes on by itself, with a
// message that waited. stuck(id): such a message could not be sent. show(count, text) shows it, and
// show(0, "") takes it away.
export function createTeller({ away, holds, stuck, show }) {
  let before = new Map();
  let wants = new Map(); // the chats that want the user, with what to say about each

  function draw(text) {
    show(wants.size, text);
  }

  return {
    // The list of chats as the server sees it now. What was so when the page opened is no news.
    seen(sessions) {
      const now = new Map(sessions.map((session) => [session.id, { running: session.running, question: session.asking ? session.question : "", turns: session.turns, stuck: stuck(session.id) }]));
      const count = wants.size;
      let news = "";
      for (const session of sessions) {
        const old = before.get(session.id);
        const said = wants.get(session.id);
        let text = "";
        if (session.asking) text = `"${session.title}" needs your answer.`;
        // A short turn can start and end between two lists; its number shows that it was there.
        else if (old && !session.running && !holds(session.id) && (old.running || session.turns > old.turns || (stuck(session.id) && !old.stuck))) text = `"${session.title}" has finished.`;
        if (text && old && away()) {
          if (session.asking && old.question === session.question) continue; // known
          wants.set(session.id, text);
          news = text;
        } else if (said && session.running && !session.asking) wants.delete(session.id); // it works again
      }
      for (const id of wants.keys()) if (!now.has(id)) wants.delete(id);
      before = now;
      if (news || wants.size !== count) draw(news);
    },
    back() {
      if (!wants.size) return;
      wants = new Map();
      draw("");
    },
  };
}

// Shows it. The app's window has the system do it: its icon asks for attention. A browser shows a
// message. The title of the page says it in both. post(body) tells the app, one after the other,
// because the last one must win.
export function createNews({ inApp, post }) {
  let last = Promise.resolve();
  let message = null;
  return (count, text) => {
    document.title = count ? `(${count}) Sophon` : "Sophon";
    if (inApp) {
      last = last.then(() => post({ count, news: Boolean(text) })).catch(() => {}); // only a hint
      return;
    }
    if (!count) {
      message?.close();
      message = null;
    }
    if (!text || permission() !== "granted") return;
    // One message at a time. A new one is heard again, also where the last one still lies.
    const shown = new Notification("Sophon", { body: text, tag: "sophon", renotify: true });
    shown.addEventListener("click", () => {
      focus();
      shown.close();
    });
    message = shown;
  };
}

// Whether a browser may show messages of this page: "granted", "denied", "default" (not asked
// yet), or "" where it cannot, as in the app's own window.
export function permission() {
  return typeof Notification === "undefined" ? "" : Notification.permission;
}
