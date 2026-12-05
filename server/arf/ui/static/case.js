// The page of one case: the way back to the cases, the header with its four
// figures and the attempts strip, a sticky row of links to the six sections,
// and the sections themselves, each built by its own module. What the owner
// has chosen on the page (the attempt in Evidence, the grouping of Path, what
// is opened, the older events loaded) is kept here across renders.

import { DASH, add, el, figure, icon, number, rescroll, scrollsOf, seconds, since, strip, tag, tokens,
         duration, unitsVerified } from "./dom.js";
import { result } from "./case-result.js";
import { evidence } from "./case-evidence.js";
import { path } from "./case-path.js";
import { decisions } from "./case-decisions.js";
import { cost } from "./case-cost.js";
import { record, older } from "./case-record.js";
import { know } from "./events-table.js";
import { hiddenTag } from "./hidden.js";

const SECTIONS = [["result", "Result", result], ["evidence", "Evidence", evidence],
                  ["path", "Path", path], ["decisions", "Decisions", decisions],
                  ["cost", "Cost", cost], ["record", "Record", record]];

const MISSING_PACK = "This case's pack copy is missing, so instance parameters and " +
  "the score's name are not shown.";

// ---- what is kept across renders ------------------------------------------------

// The choices on the case last shown. Each case has its own, so what is still
// being loaded for a case left behind never reaches the next one. `view` is
// the case's last render.
let kept = { id: null };

function choices(id) {
  if (kept.id !== id) {
    kept = { id, selected: null, grouping: "instance", timelines: new Set(), opened: new Set(),
             events: new Map(), more: false, epoch: null, arrived: true, view: null };
  }
  return kept;
}

// The place a hash names; nothing when it is not valid percent-encoding.
function named(hash) {
  try {
    return decodeURIComponent(hash.slice(1));
  } catch {
    return "";
  }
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

export function render(root, c, project, arrived) {
  const ui = choices(c.summary.id);
  // Events loaded of a record since rewritten are dropped.
  const rewritten = ui.epoch !== null && ui.epoch !== project.record_epoch ||
    (ui.events.size > 0 && Math.max(...ui.events.keys()) > project.last_seq);
  if (rewritten) {
    ui.events.clear();
    ui.more = false;
    ui.opened.clear();
  }
  ui.epoch = project.record_epoch;
  know(ui, c.record.events);
  ui.selected = chosen(c, ui);
  const at = places(c, ui);
  const sections = {};
  const view = {
    c, ui, sections,
    // Whether this case is still the one on the page.
    shown() {
      return kept === ui && ui.view.sections.record.isConnected;
    },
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
    // Build the named sections of the case's last render again in place,
    // keeping the focus and the scroll of what scrolls inside them.
    draw(...names) {
      const live = ui.view;
      const focused = document.activeElement?.id;
      for (const name of names) {
        const [, , build] = SECTIONS.find(([id]) => id === name);
        const scrolls = scrollsOf(live.sections[name]);
        live.sections[name].replaceChildren();
        add(live.sections[name], build(live));
        rescroll(scrolls);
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
        const shown = ui.view.sections.evidence;
        shown.scrollIntoView();
        shown.querySelector("h2").focus({ preventScroll: true });
      }
    },
  };
  const page = el("div", { class: "case" },
    el("a", { class: "crumb", href: "/" }, icon("arrow-left"), "Cases"),
    head(c),
    c.summary.stopped ? stoppedLine(c.summary.stopped) : null,  // when the source gave a reason
    c.summary.hidden ? hiddenLine(c.summary.id) : null,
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
  ui.view = view;
  // Come to (the case's first render, or the shell's arrival at its address),
  // the page goes to the place the address names.
  const come = ui.arrived || arrived;
  ui.arrived = false;
  requestAnimationFrame(() => {
    if (come && location.hash) reveal(view, location.hash);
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
         ` · tier ${s.tier} · ${s.mode} mode · ${reviews}`,
         // A run whose verified results are accepted without a further question:
         // the owner's decision that says so, by its ID.
         s.standing_acceptance
           ? [" · standing acceptance ",
              el("span", { class: "mono" }, s.standing_acceptance)]
           : null),
      el("div", { class: "tags" }, tag(ended ? "ended" : "running"),
         s.stopped !== null ? tag("stopped") : null,
         s.hidden ? hiddenTag() : null, s.ready.length ? tag("ready") : null),
      strip(s.attempt_states, true)),
    el("div", { class: "figs" },
      figure(number(s.score), (ended ? "final score" : "score so far") + named, "#result"),
      s.units
        ? figure(unitsVerified(s.units), "units verified", "#result")
        : figure(s.covered === null || s.instances === null ? DASH : `${s.covered} / ${s.instances}`,
                 "instances covered", "#result"),
      figure(span, ended ? "from start to end" : "since the start", "#cost"),
      figure(tokens(s.tokens), "tokens", "#cost")));
}

// What a stopped case's page says under its header, whose tags mark it Stopped:
// what its source said when it told the run to take no more units.
function stoppedLine(reason) {
  return el("p", { class: "lede written" }, "Its source told the run to take no more units: ", reason);
}

// What a hidden case's page says under its header: the way to show it again.
function hiddenLine(id) {
  return el("p", { class: "lede" }, "This case is hidden from the overview. ",
            el("code", {}, `/arf:hide-case ${id} --show`), " in a session shows it again.");
}

function tabs(c) {
  const counts = { path: c.path.reduce((n, t) => n + t.attempts.length, 0),
                   decisions: c.decisions.length };
  return el("nav", { class: "tabs", "aria-label": "Sections of the case" },
    SECTIONS.map(([id, name]) => el("a", { href: `#${id}` }, name,
      id in counts ? [" ", el("span", { class: "count" }, counts[id])] : null)));
}

// ---- following the page --------------------------------------------------------------

// Go to the place `hash` names, with the focus on the toggle of a row gone
// to. An event older than those loaded is loaded first, page by page, for as
// long as the case stays on the page.
async function reveal(view, hash) {
  const id = named(hash);
  if (!id) return;
  const wanted = /^event-(\d+)$/.exec(id);
  if (wanted && !document.getElementById(id)) {
    const before = view.ui.events.size;
    while (view.shown() && view.ui.more &&
           Math.min(...view.ui.events.keys()) > Number(wanted[1])) {
      try {
        await older(view);
      } catch {
        break;  // the shell's poll says that the server does not answer
      }
    }
    if (!view.shown()) return;  // another page is shown by now
    if (view.ui.events.size !== before) view.draw("record");
  }
  const place = document.getElementById(id);
  if (!place) return;
  if (location.hash !== hash) history.pushState(null, "", hash);
  place.scrollIntoView();
  if (place.matches("tr")) place.querySelector("button.toggle")?.focus({ preventScroll: true });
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
  const id = named(location.hash);
  const place = id ? document.getElementById(id) : null;
  for (const node of document.querySelectorAll(".case .at")) {
    if (node !== place) node.classList.remove("at");
  }
  if (place?.closest(".case") && place.matches("tr")) place.classList.add("at");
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
