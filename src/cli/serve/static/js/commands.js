// The commands of the message box: a "/" at its start lists what the page can open, and the skills.
// A command does its work at once; a skill is written out, and the message goes to the model with it.

// The word after a "/" that starts the message. A path such as /Users/me/a.pdf is none.
export function commandOf(text) {
  return /^\s*\/([a-z0-9][\w-]*)(?=\s|$)/i.exec(text)?.[1].toLowerCase() || "";
}

// What stands after that word.
export function restOf(text) {
  return commandOf(text) ? text.replace(/^\s*\/\S+\s*/, "") : text;
}

// The "/word" at the start of the text that the caret is in, as nameAt gives the @name.
export function commandAt(text, caret) {
  const found = /^\/([\w-]*)$/.exec(text.slice(0, caret));
  if (!found) return null;
  const rest = /^[^\s]*/.exec(text.slice(caret))[0];
  if (rest.includes("/")) return null;
  // A "/" that was put before a text: its first word is no part of the command.
  return { start: 1, end: found[1] ? caret + rest.length : caret, part: found[1] };
}

// own: [{ name, about, run }]. skills() answers [{ name, about }] of the open chat.
export function createCommands({ own, skills }) {
  return {
    // The one with this name, then those whose name starts with the part, then those that hold it.
    async find(part) {
      const known = await skills().catch(() => []); // the page's own work without them
      const wanted = part.toLowerCase();
      const names = new Set(own.map((one) => one.name));
      const all = [...own, ...known.filter((one) => !names.has(one.name))];
      const rank = (one) => (one.name === wanted ? 0 : one.name.startsWith(wanted) ? 1 : one.name.includes(wanted) ? 2 : 3);
      return all.filter((one) => rank(one) < 3).sort((a, b) => rank(a) - rank(b));
    },
    // Does what the text says when it is a command of the page. The server knows the skills.
    run(text) {
      const command = own.find((one) => one.name === commandOf(text));
      command?.run();
      return Boolean(command);
    },
  };
}
