// Tells the user, while another window is in front, that a reply is ready or that a chat waits for
// an answer. It names the chat and nothing of what was said: others may see the screen.

// away() says whether the user looks elsewhere. holds(id): the chat goes on by itself, with a
// message that waited. show(count, text) shows it, and show(0, "") takes it away.
export function createTeller({ away, holds, show }) {
  let before = new Map();
  let wants = new Map(); // the chats that want the user, with what to say about each

  function draw(text) {
    show(wants.size, text);
  }

  return {
    // The list of chats as the server sees it now. What was so when the page opened is no news.
    seen(sessions) {
      const now = new Map(sessions.map((session) => [session.id, { running: session.running, asking: Boolean(session.asking) }]));
      const count = wants.size;
      let news = "";
      for (const session of sessions) {
        const old = before.get(session.id);
        const said = wants.get(session.id);
        let text = "";
        if (session.asking) text = `"${session.title}" needs your answer.`;
        else if (old?.running && !session.running && !holds(session.id)) text = `"${session.title}" is ready.`;
        if (text && old && away()) {
          if (session.asking && old.asking) continue; // known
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

// Whether a browser may show messages of this page: "granted", "denied", "default" (not asked
// yet), or "" where it cannot, as in the app's own window.
export function permission() {
  return typeof Notification === "undefined" ? "" : Notification.permission;
}
