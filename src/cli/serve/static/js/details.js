// The details panel: context use, changed files, checks and the settings the session runs with.

import { shortTokens } from "./controls.js";
import { plainText } from "./model.js";
import { el, fileButton } from "./render.js";

export function renderDetails(view, facts) {
  renderContext(document.getElementById("context"), view.context, view.filled);
  renderChanges(document.getElementById("changes"), view.files);
  renderChecks(view.checks);
  renderFacts(document.getElementById("session-facts"), facts);
}

function renderContext(box, context, filled) {
  if (!context) {
    box.replaceChildren(el("p", "muted", "Shown after the first reply."));
    return;
  }
  const span = Math.max(1, Number(context.window) || 1);
  const total = Number(context.total) || 0;
  const meter = el("div", "meter");
  const fill = el("span");
  fill.style.setProperty("--share", `${Math.min(100, (total / span) * 100).toFixed(1)}%`);
  meter.appendChild(fill);
  const list = el("dl", "facts");
  for (const section of context.sections || []) {
    if (Number(section.tokens) > 0) list.append(el("dt", "", section.name), el("dd", "", shortTokens(section.tokens, span)));
  }
  const counted = filled ? [el("p", "muted", `The parts are estimates. The model counted ${filled.toLocaleString("en")} tokens for its last reply.`)] : [];
  box.replaceChildren(el("p", "", `About ${shortTokens(total, span)} of ${context.window_known === false ? "~" : ""}${shortTokens(span, span)} tokens`), meter, list, ...counted);
}

function renderChanges(list, files) {
  const paths = [...files.keys()];
  list.replaceChildren(...(paths.length ? paths.map(fileRow) : [el("li", "muted", "None yet.")]));
}

function fileRow(path) {
  const row = el("li");
  row.appendChild(fileButton(path, "file-name", { path }));
  return row;
}

// completion.check carries counts, not a list: how many checks ran, and how the gate ended.
function renderChecks(checks) {
  document.getElementById("checks-section").hidden = !checks;
  if (!checks) return;
  document.getElementById("checks").textContent = `${plainText(checks.checks) || 0} of ${plainText(checks.max_checks) || "?"} run · ${plainText(checks.outcome) || "unknown"}`;
}

function renderFacts(list, facts) {
  if (!facts) {
    list.replaceChildren();
    return;
  }
  const network = { true: "on", false: "off" }[String(facts.network)] || "unknown";
  const pairs = [
    ["Backend", facts.backend || "none"],
    ["Energy", facts.energy ? facts.energy.regime : "local"],
    ["Sandbox", facts.sandbox_profile || facts.sandbox_mode || "unknown"],
    ["Network", network],
    ["New files at root", facts.root_create && facts.root_create.allowed ? "allowed" : "not allowed"],
    ["AGENTS.md", facts.rules?.found ? (facts.rules.trusted ? "followed" : "not followed") : "none"],
    ["Hooks", hookSummary(facts.hooks || [])],
  ];
  document.getElementById("folder").textContent = facts.project_root || "";
  list.replaceChildren(...pairs.flatMap(([label, value]) => [el("dt", "", label), el("dd", "", value)]));
}

// The hook status lines end with one line per hook: "approved: ..." or "NOT approved: ...".
function hookSummary(lines) {
  const approved = lines.filter((line) => /^\s*approved:/.test(line)).length;
  const waiting = lines.filter((line) => /^\s*NOT approved:/.test(line)).length;
  if (approved === 0 && waiting === 0) return "none";
  return `${approved} approved${waiting ? `, ${waiting} not approved` : ""}`;
}
