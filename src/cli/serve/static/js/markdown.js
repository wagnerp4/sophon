// The markdown subset the chat shows: headings, lists, quotes, tables, rules, code, bold, italic
// and links. parseBlocks and parseInline are pure; anything they do not know stays plain text.

const FENCE = /^(\s*)(```+|~~~+)\s*([\w+#.-]*)/;
const HEADING = /^(#{1,6})\s+(.*?)\s*#*$/;
const RULE = /^\s*([-*_])(\s*\1){2,}\s*$/;
const ITEM = /^(\s*)([-*+]|\d{1,9}[.)])\s+(.*)$/;
const QUOTE = /^\s*>\s?(.*)$/;
const TABLE_RULE = /^\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*$/;

export function parseBlocks(text) {
  const lines = String(text).replace(/\r\n?/g, "\n").split("\n");
  const blocks = [];
  let at = 0;
  while (at < lines.length) {
    const line = lines[at];
    if (line.trim() === "") {
      at += 1;
      continue;
    }
    const fence = FENCE.exec(line);
    if (fence) {
      const body = [];
      at += 1;
      while (at < lines.length && !lines[at].trim().startsWith(fence[2])) body.push(lines[at++]);
      at += 1;
      blocks.push({ type: "code", lang: fence[3], text: body.map((row) => dedent(row, fence[1].length)).join("\n") });
      continue;
    }
    const heading = HEADING.exec(line);
    if (heading) {
      blocks.push({ type: "heading", level: heading[1].length, text: heading[2] });
      at += 1;
      continue;
    }
    if (RULE.test(line)) {
      blocks.push({ type: "rule" });
      at += 1;
      continue;
    }
    if (QUOTE.test(line)) {
      const body = [];
      while (at < lines.length && QUOTE.test(lines[at])) body.push(QUOTE.exec(lines[at++])[1]);
      blocks.push({ type: "quote", text: body.join("\n") });
      continue;
    }
    if (ITEM.test(line)) {
      const items = [];
      while (at < lines.length && lines[at].trim() !== "" && !FENCE.test(lines[at])) {
        const item = ITEM.exec(lines[at]);
        if (item) items.push({ depth: Math.min(3, Math.floor(item[1].replace(/\t/g, "  ").length / 2)), marker: item[2], text: item[3] });
        else items[items.length - 1].text += ` ${lines[at].trim()}`;
        at += 1;
        // A blank line between items does not end the list.
        if (at + 1 < lines.length && lines[at].trim() === "" && ITEM.test(lines[at + 1])) at += 1;
      }
      blocks.push({ type: "list", items });
      continue;
    }
    if (line.includes("|") && at + 1 < lines.length && lines[at + 1].includes("|") && TABLE_RULE.test(lines[at + 1])) {
      const head = cells(line);
      const rows = [];
      at += 2;
      while (at < lines.length && lines[at].includes("|") && lines[at].trim() !== "") rows.push(cells(lines[at++]));
      blocks.push({ type: "table", head, rows });
      continue;
    }
    const body = [];
    while (at < lines.length && lines[at].trim() !== "" && !(body.length && startsBlock(lines[at]))) body.push(lines[at++]);
    blocks.push({ type: "paragraph", text: body.join("\n") });
  }
  return blocks;
}

// A fence inside a list item is indented with it; its code is not.
function dedent(line, width) {
  return line.slice(Math.min(width, line.length - line.trimStart().length));
}

function startsBlock(line) {
  return FENCE.test(line) || HEADING.test(line) || RULE.test(line) || ITEM.test(line) || QUOTE.test(line);
}

function cells(line) {
  return line.trim().replace(/^\|/, "").replace(/\|$/, "").split("|").map((cell) => cell.trim());
}

const INLINE = /(`+)([^`]|[^`][\s\S]*?[^`])\1(?!`)|\*\*(\S(?:[\s\S]*?\S)?)\*\*|(?<![\w*])\*([^\s*](?:[^*\n]*[^\s*])?)\*(?![\w*])|\[([^\]\n]+)\]\((https?:\/\/[^\s)]+)\)/g;

// Pieces of one line: { type: "text" | "code" | "bold" | "italic" | "link", text, href? }.
export function parseInline(text) {
  const pieces = [];
  let last = 0;
  for (const match of String(text).matchAll(INLINE)) {
    if (match.index > last) pieces.push({ type: "text", text: text.slice(last, match.index) });
    if (match[2] !== undefined) pieces.push({ type: "code", text: match[2].trim() });
    else if (match[3] !== undefined) pieces.push({ type: "bold", text: match[3] });
    else if (match[4] !== undefined) pieces.push({ type: "italic", text: match[4] });
    else pieces.push({ type: "link", text: match[5], href: match[6] });
    last = match.index + match[0].length;
  }
  if (last < text.length) pieces.push({ type: "text", text: text.slice(last) });
  return pieces;
}
