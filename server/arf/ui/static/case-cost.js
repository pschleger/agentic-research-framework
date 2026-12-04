// Cost: tokens by role as stacked bars with the numbers beside them, tokens
// by agent with the usage records each row sums, and the agents' time beside
// the time the case has taken.

import { el, duration, number, plain, seconds, table } from "./dom.js";

const SVG = "http://www.w3.org/2000/svg";
// The kinds of token in the order they are shown; any other kind follows.
const KINDS = ["input", "cache_read", "cache_creation", "output"];
const NOT_YET = "Usage is recorded when an agent stops, so a running agent's tokens appear then.";

// The kinds of token that `bys` (tokens by kind, one object per row) count,
// in the order they are shown.
export function kindsOf(bys) {
  const seen = new Set();
  for (const by of bys) {
    for (const k of Object.keys(by)) if (k !== "wall_clock_s") seen.add(k);
  }
  return [...KINDS.filter((k) => seen.has(k)), ...[...seen].filter((k) => !KINDS.includes(k))];
}

// A kind of token as a column names it: "Input", "Cache read".
export function kindName(kind) {
  const words = plain(kind);
  return words.charAt(0).toUpperCase() + words.slice(1);
}

function swatch(kind) {
  return el("i", { class: `swatch ${KINDS.includes(kind) ? `c-${kind}` : "c-other"}`, "aria-hidden": "true" });
}

// The tokens of `by` over `kinds`.
export function total(by, kinds) {
  return kinds.reduce((n, k) => n + (by[k] ?? 0), 0);
}

// A stacked bar of `by`'s tokens by kind, `most` tokens filling its width.
function bar(by, kinds, most) {
  const svg = document.createElementNS(SVG, "svg");
  svg.setAttribute("class", "bar");
  svg.setAttribute("viewBox", "0 0 1000 8");
  svg.setAttribute("preserveAspectRatio", "none");
  svg.setAttribute("aria-hidden", "true");
  let x = 0;
  for (const k of kinds) {
    const width = most ? (by[k] ?? 0) / most * 1000 : 0;
    if (!width) continue;
    const rect = document.createElementNS(SVG, "rect");
    rect.setAttribute("class", KINDS.includes(k) ? `c-${k}` : "c-other");
    rect.setAttribute("x", x);
    rect.setAttribute("y", 0);
    rect.setAttribute("width", width);
    rect.setAttribute("height", 8);
    svg.append(rect);
    x += width;
  }
  return svg;
}

// The usage records a row sums, each a link to the event that recorded it.
function records(usage) {
  return usage.flatMap((u, i) => [
    i ? " " : null, el("a", { class: "mono id", href: `#event-${u.seq}` }, u.id)]);
}

export function cost(view) {
  const { c } = view;
  const head = el("h2", { id: "cost-h" }, "Cost");
  const open = c.summary.state !== "ended";
  const roles = Object.entries(c.cost.by_role);
  // An ended case took from its start to its end, as its header says; an open
  // one is measured to the last event recorded, which the record holds.
  const took = open
    ? `${duration(c.cost.wall_clock_s)} from the case's start to its last event so far.`
    : `${duration(seconds(c.summary.started_at, c.summary.ended_at))} from start to end.`;
  const times = el("p", { class: "about" },
    roles.length ? `Agent time ${duration(c.cost.agent_time_s)}, summed over ` +
      `${c.cost.by_agent.length} ${c.cost.by_agent.length === 1 ? "agent" : "agents"} · ` : null,
    took, open ? ` ${NOT_YET}` : null);
  if (!roles.length) {
    return [head, times, el("p", { class: "none" }, "No usage is recorded for this case yet.")];
  }
  const kinds = kindsOf(Object.values(c.cost.by_role));
  const most = Math.max(...roles.map(([, by]) => total(by, kinds)));
  const kindColumns = kinds.map((k) => ({ label: [swatch(k), kindName(k)], num: true }));
  const byRole = table(
    [{ label: "Role" }, { label: "Tokens by kind" }, ...kindColumns,
     { label: "Total", num: true }, { label: "Agent time", num: true }],
    roles.map(([role, by]) => [plain(role), bar(by, kinds, most),
                               ...kinds.map((k) => number(by[k] ?? 0)),
                               number(total(by, kinds)), duration(by.wall_clock_s)]),
    "Tokens by role", "cost-by-role");
  const byAgent = table(
    [{ label: "Agent" }, { label: "Role" }, ...kinds.map((k) => ({ label: kindName(k), num: true })),
     { label: "Total", num: true }, { label: "Agent time", num: true }, { label: "Usage" }],
    c.cost.by_agent.map((a) => [a.agent_id, plain(a.role),
                                ...kinds.map((k) => number(a.tokens[k] ?? 0)),
                                number(total(a.tokens, kinds)), duration(a.wall_clock_s),
                                records(a.usage)]),
    "Tokens by agent", "cost-by-agent");
  return [head, times, el("h3", {}, "By role"), byRole, el("h3", {}, "By agent"), byAgent];
}
