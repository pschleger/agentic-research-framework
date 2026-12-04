// Instance: what the project holds. The project's store, its record and the
// sizes on disk of what the ledger service keeps; then each pack with its
// cases, events, records, artifacts and the sizes of its directories, opening
// to its cases. Hidden cases are always listed here, marked. The page only
// reads.

import { api } from "./api.js";
import { DASH, add, bytes, el, icon, moment, number, table, tag, when,
         whenRowClicked } from "./dom.js";
import { hiddenTag } from "./hidden.js";

export function load() {
  return api("/api/instance");
}

// The packs opened, by name, kept for the page's lifetime.
const opened = new Set();

function counted(n, one, many) {
  return number(n) + " " + (n === 1 ? one : many);
}

export function render(root, held, project) {
  root.append(el("header", { class: "page-head" }, el("h1", {}, "Instance")));
  if (!project.record) {
    root.append(el("p", { class: "lede" }, "The project has no record yet."));
    return;
  }
  const { project: facts, packs } = held;
  root.append(el("p", { class: "lede" }, lede(facts, packs)));
  root.append(el("section", { "aria-labelledby": "project" },
    el("h2", { id: "project" }, "Project"),
    table([{ label: "What", head: true }, { label: "Value" }], projectRows(facts),
          "The project's store, its record and their sizes on disk", "project-table"),
    facts.store === "cyoda"
      ? el("p", { class: "about" }, "The database keeps the history of removed packs, " +
                                    "so its size does not fall when a pack is removed.")
      : null));
  if (!packs.length) return;
  root.append(el("section", { "aria-labelledby": "packs" },
    el("h2", { id: "packs" }, "Packs ", el("span", { class: "count" }, packs.length)),
    el("p", { class: "about" }, "A pack is listed with its cases, events, records and artifacts, " +
                                  "and the size on disk of its directory and its cases' directories. ",
       el("code", {}, "/arf:remove-pack"), " in a session shows what removing a pack would take."),
    packsTable(packs)));
}

// One sentence: the packs, cases and events the record holds, and its store.
function lede(facts, packs) {
  if (!packs.length) return "The record holds no pack yet.";
  const cases = packs.reduce((n, p) => n + p.cases, 0);
  const store = { cyoda: "Cyoda", file: "a file" }[facts.store] ??
    (facts.store ? `the ${facts.store} store` : null);
  return `The record holds ${counted(packs.length, "pack", "packs")}, ` +
    `${counted(cases, "case", "cases")} and ${counted(facts.last_seq, "event", "events")}` +
    (store ? `, kept in ${store}.` : ".");
}

// ---- the project ---------------------------------------------------------------

const STORES = { cyoda: "Cyoda", file: "File" };
const INSTANCE = { running: "Running", unavailable: "Unavailable" };
const PORTS = ["HTTP", "gRPC", "admin"];

// A size or a count among words, as the tables' figures are set.
function figure(text) {
  return el("span", { class: "mono-figure" }, text);
}

// The project's facts as rows of what and value: the Cyoda lines only for a
// record kept in Cyoda.
export function projectRows(facts) {
  const cyoda = facts.store === "cyoda";
  const seq = el("span", { class: "mono" }, facts.last_seq);
  const events = [figure(number(facts.last_seq)), facts.last_seq === 1 ? " event" : " events"];
  const rows = [
    ["Store", facts.store ? STORES[facts.store] ?? facts.store : DASH],
    cyoda ? ["Instance", INSTANCE[facts.instance] ?? facts.instance ?? "Not running"] : null,
    cyoda ? ["Ports", facts.ports
      ? facts.ports.map((port, i) => [i ? ", " : null, `${PORTS[i]} `, el("span", { class: "mono" }, port)])
      : DASH] : null,
    ["Record", facts.problem
      ? [["Verified to seq ", seq, " only"], el("p", { class: "why written" }, facts.problem)]
      : ["Verified to seq ", seq, ", ", events]],
    ["Record on disk", figure(bytes(facts.record_bytes))],
    ["Artifacts on disk", figure(bytes(facts.artifacts_bytes))],
    ["Pack copies on disk", figure(bytes(facts.packs_bytes))],
  ];
  return rows.filter(Boolean);
}

// ---- the packs ------------------------------------------------------------------

const COLUMNS = [
  ["toggle", "Case list"], ["pack", "Pack"], ["cases", "Cases", true], ["last", "Last activity"],
  ["events", "Events", true], ["records", "Records", true], ["artifacts", "Artifacts", true],
  ["source", "Pack on disk", true], ["runs", "Runs on disk", true],
];

function packsTable(packs) {
  const head = el("tr", {}, COLUMNS.map(([k, label, num]) =>
    el("th", { scope: "col", class: num ? "num" : k === "toggle" ? "tight" : null },
       k === "toggle" ? el("span", { class: "hidden" }, label) : label)));
  return el("div", { class: "table-wrap", id: "packs-table" },
    el("table", {}, el("caption", {}, "The project's packs, each opening to its cases"),
      el("thead", {}, head), el("tbody", {}, packs.map((p, i) => packRows(p, i)))));
}

function second(...lines) {
  const said = lines.filter(Boolean);
  return said.length ? el("div", { class: "meta" }, said.join(" · ")) : null;
}

// A pack's row and, under it, the row that holds its cases. Their elements
// are named by the pack's place in the list, `i`: a name is any string, and
// is shown only as text.
function packRows(p, i) {
  const open = opened.has(p.pack);
  const detail = el("tr", { class: "detail", id: `cases-${i}`, hidden: !open },
                    el("td", { colspan: COLUMNS.length }, open ? cases(p) : null));
  const toggle = el("button", { type: "button", class: "toggle", id: `open-${i}`,
                                "aria-expanded": String(open), "aria-controls": detail.id,
                                "aria-label": `Cases of ${p.pack}` }, icon("chevron-right"));
  toggle.addEventListener("click", () => {
    const now = !opened.has(p.pack);
    if (now) opened.add(p.pack);
    else opened.delete(p.pack);
    toggle.setAttribute("aria-expanded", String(now));
    detail.hidden = !now;
    if (now && !detail.firstChild.firstChild) add(detail.firstChild, cases(p));
  });
  const records = Object.values(p.records).reduce((n, c) => n + c, 0);
  const cells = {
    toggle,
    pack: [el("span", { class: "id" }, p.pack), p.source ? null : tag("missing", "Source missing")],
    cases: [number(p.cases), second(p.running && `${number(p.running)} running`,
                                    p.hidden && `${number(p.hidden)} hidden`)],
    last: moment(p.last_at, when(p.last_at)),
    events: number(p.events),
    records: number(records),
    artifacts: [`${number(p.artifacts)} · ${bytes(p.artifacts_bytes)}`,
                second(p.shared_artifacts && `${number(p.shared_artifacts)} shared with another pack`)],
    source: bytes(p.source_bytes),
    runs: bytes(p.runs_bytes),
  };
  const row = el("tr", { id: `pack-${i}`, class: "opens" },
    COLUMNS.map(([k, , num]) => el("td", { class: num ? "num" : k === "toggle" ? "tight" : null },
                                   cells[k])));
  whenRowClicked(row, () => toggle.click());
  return [row, detail];
}

function caseHref(id) {
  return `/case/${encodeURIComponent(id)}`;
}

// What an opened pack shows: its cases, newest first, then its records by
// kind.
function cases(p) {
  const kinds = Object.entries(p.records);
  const counts = p.runs.reduce((n, r) => n + r.events, 0);
  return [
    p.runs.length ? el("table", { class: "inner" },
      el("caption", {}, `Cases of ${p.pack}, newest first`),
      el("thead", {}, el("tr", {}, [["Case"], ["Tier"], ["State"], ["Ended"], ["Events", true],
                                    ["On disk", true]].map(([label, num]) =>
        el("th", { scope: "col", class: num ? "num" : null }, label)))),
      el("tbody", {}, p.runs.map((r) => el("tr", {},
        el("td", {}, el("a", { class: "mono id", href: caseHref(r.id) }, r.id),
           r.hidden ? hiddenTag() : null),
        el("td", {}, r.tier),
        el("td", {}, tag(r.state === "ended" ? "ended" : "running")),
        el("td", {}, moment(r.ended_at, when(r.ended_at))),
        el("td", { class: "num" }, number(r.events)),
        el("td", { class: "num" }, bytes(r.runs_bytes))))))
      : el("p", { class: "none" }, "The pack has no case."),
    // Events on records the cases share count for each of them.
    counts > p.events
      ? el("p", { class: "held" }, "Events on a target that several cases share are counted for each case.")
      : null,
    el("p", { class: "held" }, kinds.length
      ? ["Records by kind: ", kinds.map(([kind, n], i) =>
          [i ? " · " : null, el("span", { class: "mono" }, `${kind} ${number(n)}`)]), "."]
      : "The pack holds no record."),
  ];
}
