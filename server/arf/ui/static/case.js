// The page of one case: the way back to the cases, the header with its four
// figures and the attempts strip, a sticky row of links to the six sections,
// and the sections themselves, each built by its own module. What the owner
// has chosen on the page (the attempt in Evidence, the grouping of Path, what
// is opened, the older events loaded) is kept here across renders.

import { DASH, add, el, figure, icon, number, seconds, since, strip, tag, tokens, duration } from "./dom.js";
import { result } from "./case-result.js";
import { evidence } from "./case-evidence.js";
import { path } from "./case-path.js";
import { decisions } from "./case-decisions.js";
import { cost } from "./case-cost.js";
import { record, older } from "./case-record.js";

const SECTIONS = [["result", "Result", result], ["evidence", "Evidence", evidence],
                  ["path", "Path", path], ["decisions", "Decisions", decisions],
                  ["cost", "Cost", cost], ["record", "Record", record]];

const MISSING_PACK = "This case's pack copy is missing, so instance parameters and " +
  "the score's name are not shown.";

// ---- what is kept across renders ------------------------------------------------

const kept = { id: null };

function choices(id) {
  if (kept.id !== id) {
    Object.assign(kept, { id, selected: null, grouping: "instance", timelines: new Set(),
                          opened: new Set(), events: new Map(), more: false, arrived: true });
  }
  return kept;
}

// Take a page of the run's events into the events known. A page that does not
// reach the events known replaces them, so the table never has a gap.
function know(ui, page) {
  const seqs = page.events.map((e) => e.seq);
  const reaches = !ui.events.size || !page.more ||
    Math.min(...seqs) <= Math.max(...ui.events.keys()) + 1;
  if (!reaches) ui.events.clear();
  const oldest = ui.events.size ? Math.min(...ui.events.keys()) : Infinity;
  for (const e of page.events) ui.events.set(e.seq, e);
  if (!seqs.length || Math.min(...seqs) <= oldest) ui.more = page.more;
}

// The attempt Evidence shows: the one chosen while it still has evidence,
// else the first that is ready for the owner, else the first instance's best,
// else the first with evidence.
function chosen(c, ui) {
  const has = new Set(c.evidence.map((e) => e.attempt_id));
  if (has.has(ui.selected)) return ui.selected;
  const ready = c.ready.find((r) => r.kind === "attempt" && has.has(r.id));
  const best = c.result.rows.find((r) => has.has(r.attempt_id));
  return ready?.id ?? best?.attempt_id ?? c.evidence[0]?.attempt_id ?? null;
}

// ---- where each record is shown ---------------------------------------------------

// The place on the page of every record the case names: an attempt and a
// target in Path, a decision in Decisions, any other record at the event that
// created it.
function places(c, ui) {
  const at = new Map();
  for (const { target, attempts } of c.path) {
    at.set(target.id, target.id);
    for (const a of attempts) at.set(a.id, a.id);
  }
  for (const d of c.decisions) at.set(d.id, d.id);
  const created = (id, seq) => { if (!at.has(id)) at.set(id, `event-${seq}`); };
  for (const { attempts } of c.path) {
    for (const a of attempts) for (const step of a.timeline) created(step.record_id, step.seq);
  }
  for (const e of [...ui.events.values()].sort((a, b) => a.seq - b.seq)) {
    if (e.op === "create") created(e.id, e.seq);
  }
  return at;
}

// ---- the page -----------------------------------------------------------------------

export function render(root, c) {
  const ui = choices(c.summary.id);
  know(ui, c.record.events);
  ui.selected = chosen(c, ui);
  const at = places(c, ui);
  const sections = {};
  const view = {
    c, ui,
    // A record's ID as a link to where the page shows it, or as text when the
    // page does not show it or `here` is that place.
    ref(id, here) {
      if (!id) return DASH;
      const place = at.get(id);
      return place && place !== here ? el("a", { class: "mono id", href: `#${place}` }, id)
                                     : el("span", { class: "mono id" }, id);
    },
    // An event's `seq` as a link to its row in Record.
    seq(seq) {
      return el("a", { class: "mono", href: `#event-${seq}` }, seq);
    },
    // Build the named sections again in place, keeping the focus.
    draw(...names) {
      const focused = document.activeElement?.id;
      for (const name of names) {
        const [, , build] = SECTIONS.find(([id]) => id === name);
        sections[name].replaceChildren();
        add(sections[name], build(view));
      }
      if (focused && document.activeElement?.id !== focused) {
        document.getElementById(focused)?.focus({ preventScroll: true });
      }
      mark();
    },
    // Show `attemptId` in Evidence; with `move`, go there.
    select(attemptId, move = false) {
      ui.selected = attemptId;
      view.draw("result", "evidence", "path");
      if (move) {
        sections.evidence.scrollIntoView();
        sections.evidence.querySelector("h2").focus({ preventScroll: true });
      }
    },
  };
  const page = el("div", { class: "case" },
    el("a", { class: "crumb", href: "/" }, icon("arrow-left"), "Cases"),
    head(c),
    c.summary.pack_missing ? el("p", { class: "lede" }, MISSING_PACK) : null,
    tabs(c));
  for (const [id, , build] of SECTIONS) {
    sections[id] = el("section", { id, "aria-labelledby": `${id}-h` }, build(view));
    page.append(sections[id]);
  }
  page.addEventListener("click", (event) => {
    const link = event.target.closest('a[href^="#event-"]');
    if (!link || document.getElementById(link.hash.slice(1))) return;
    event.preventDefault();
    reveal(view, link.hash);
  });
  root.append(page);
  const arrived = ui.arrived;
  ui.arrived = false;
  requestAnimationFrame(() => {
    if (arrived && location.hash) reveal(view, location.hash);
    mark();
  });
}

function head(c) {
  const s = c.summary;
  const ended = s.state === "ended";
  const reviews = `${s.required_reviews} ${s.required_reviews === 1 ? "review" : "reviews"} required`;
  const span = ended ? duration(seconds(s.started_at, s.ended_at)) : since(s.started_at);
  const named = s.score_name ? ` · ${s.score_name}` : "";
  return el("header", { class: "page-head case-head" },
    el("div", { class: "case-id" },
      el("h1", {}, s.pack),
      el("p", { class: "sub" }, el("span", { class: "mono" }, s.id),
         ` · tier ${s.tier} · ${s.mode} mode · ${reviews}`),
      el("div", { class: "tags" }, tag(ended ? "ended" : "running"),
         s.ready.length ? tag("ready") : null),
      strip(s.attempt_states)),
    el("div", { class: "figs" },
      figure(number(s.score), (ended ? "final score" : "score so far") + named),
      figure(s.covered === null || s.instances === null ? DASH : `${s.covered} / ${s.instances}`,
             "instances covered"),
      figure(span, ended ? "duration" : "elapsed"),
      figure(tokens(s.tokens), "tokens")));
}

function tabs(c) {
  const counts = { path: c.path.reduce((n, t) => n + t.attempts.length, 0),
                   decisions: c.decisions.length };
  return el("nav", { class: "tabs", "aria-label": "Sections of the case" },
    SECTIONS.map(([id, name]) => el("a", { href: `#${id}` }, name,
      id in counts ? [" ", el("span", { class: "count" }, counts[id])] : null)));
}

// ---- following the page --------------------------------------------------------------

// Go to the place `hash` names. An event older than those loaded is loaded
// first, page by page.
async function reveal(view, hash) {
  const id = decodeURIComponent(hash.slice(1));
  const wanted = /^event-(\d+)$/.exec(id);
  if (wanted && !document.getElementById(id)) {
    const before = view.ui.events.size;
    while (view.ui.more && Math.min(...view.ui.events.keys()) > Number(wanted[1])) {
      try {
        await older(view);
      } catch {
        break;  // the shell's poll says that the server does not answer
      }
    }
    if (view.ui.id !== view.c.summary.id) return;  // another case is shown by now
    if (view.ui.events.size !== before) view.draw("record");
  }
  const place = document.getElementById(id);
  if (!place) return;
  if (location.hash !== hash) history.pushState(null, "", hash);
  place.scrollIntoView();
  mark();
}

// Mark the section the page is scrolled to in the row of links, and the
// place the address names.
function mark() {
  const row = document.querySelector(".tabs");
  if (!row) return;
  const line = row.getBoundingClientRect().bottom + 24;
  let current = SECTIONS[0][0];
  for (const [id] of SECTIONS) {
    const section = document.getElementById(id);
    if (section && section.getBoundingClientRect().top <= line) current = id;
  }
  const end = document.documentElement;
  if (window.scrollY > 0 && window.innerHeight + window.scrollY >= end.scrollHeight - 2) {
    current = SECTIONS.at(-1)[0];
  }
  for (const a of row.querySelectorAll("a")) {
    if (a.hash === `#${current}`) a.setAttribute("aria-current", "location");
    else a.removeAttribute("aria-current");
  }
  const named = location.hash ? document.getElementById(decodeURIComponent(location.hash.slice(1))) : null;
  for (const node of document.querySelectorAll(".case .at")) {
    if (node !== named) node.classList.remove("at");
  }
  if (named?.closest(".case") && named.matches("tr")) named.classList.add("at");
}

let waiting = false;
window.addEventListener("scroll", () => {
  if (waiting) return;
  waiting = true;
  requestAnimationFrame(() => {
    waiting = false;
    mark();
  });
}, { passive: true });
window.addEventListener("hashchange", mark);
