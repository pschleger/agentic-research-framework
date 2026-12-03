// Activity: the project's record across its cases, newest first, in the table
// of a case's Record section with a column naming each event's cases; older
// events by the page; one filter by case. Hidden cases are left out unless
// the switch shows them.

import { api } from "./api.js";
import { DASH, add, el, icon, moment, number, rescroll, scrollsOf, when } from "./dom.js";
import { eventColumns, eventRows, know } from "./events-table.js";
import { hiddenSwitch, hiddenTag, showHidden } from "./hidden.js";

// What the page keeps for its lifetime: the case chosen (null for all), the
// query the loaded events answer, those events and their cases by `seq`, the
// rows opened, whether older events remain, how often the events were dropped,
// the record's epoch they were read in, and the last render's `draw`.
const kept = { chosen: null, query: null, events: new Map(), runs: new Map(), opened: new Set(),
               more: false, dropped: 0, epoch: null, draw: null };

// The query for the page's choices: the chosen case's events, else every
// event, those of hidden cases only with the switch on.
function query() {
  if (kept.chosen !== null) return `run=${encodeURIComponent(kept.chosen)}`;
  return showHidden() ? "" : "skip_hidden=1";
}

function page(q, before) {
  return api(`/api/events?${[q, before ? `before=${before}` : ""].filter(Boolean).join("&")}`);
}

// Read the view again: what the shell does on a poll, asked for here when a
// choice changes what is read.
function reread() {
  document.dispatchEvent(new Event("arf-ui:show"));
}

// The cases and the newest page of events for the page's choices, with the
// record's latest event for the lede.
export async function load() {
  const q = query();
  const [cases, newest] = await Promise.all([api("/api/cases"), page(q)]);
  const latest = newest.events[0]?.seq === newest.last_seq
    ? newest.events[0] : (await api("/api/events?limit=1")).events[0];
  return { cases, newest, query: q, latest: latest ?? null };
}

// Take the newest page into the events loaded. Events of another query are
// dropped first, and so are all of them when the record was read again from
// the start (its epoch changed) or ends below the newest event loaded: they
// are of a record that was rewritten. A page that leaves a gap drops the
// events loaded, and with them any older page still being read.
function take(data, project) {
  const rewritten = kept.epoch !== null && kept.epoch !== project.record_epoch ||
    (kept.events.size > 0 && Math.max(...kept.events.keys()) > data.newest.last_seq);
  if (rewritten) {
    drop();
    kept.opened.clear();
  }
  kept.epoch = project.record_epoch;
  if (kept.query !== data.query) {
    drop();
    kept.query = data.query;
  }
  if (know(kept, data.newest)) kept.dropped += 1;
  for (const seq of kept.runs.keys()) if (!kept.events.has(seq)) kept.runs.delete(seq);
  for (const [seq, runs] of Object.entries(data.newest.runs)) kept.runs.set(Number(seq), runs);
}

function drop() {
  kept.query = null;
  kept.events.clear();
  kept.runs.clear();
  kept.more = false;
  kept.dropped += 1;
}

function newestFirst(a, b) {
  return (b.started_at ?? "").localeCompare(a.started_at ?? "") || b.id.localeCompare(a.id);
}

function caseHref(id) {
  return `/case/${encodeURIComponent(id)}`;
}

export function render(root, data, project) {
  root.append(el("header", { class: "page-head" }, el("h1", {}, "Activity")));
  if (!project.record || !project.last_seq) {
    root.append(el("p", { class: "lede" }, "The record holds no event yet."));
    return;
  }
  const count = project.last_seq;
  root.append(el("p", { class: "lede" },
    `The record holds ${number(count)} ${count === 1 ? "event" : "events"}`,
    data.latest?.at ? [", the latest at ", moment(data.latest.at, when(data.latest.at))] : null, "."));
  const all = [...data.cases.running, ...data.cases.completed].sort(newestFirst);
  const hidden = new Set(all.filter((c) => c.hidden).map((c) => c.id));
  // A chosen case that is no longer offered (hidden since, with the switch off)
  // gives way to all cases.
  if (kept.chosen !== null && hidden.has(kept.chosen) && !showHidden()) kept.chosen = null;
  if (data.query === query()) {
    take(data, project);
  } else {
    drop();
    reread();
  }
  const section = el("section", { "aria-labelledby": "events" });
  const draw = () => {
    const live = section.isConnected;
    const focused = live ? document.activeElement?.id : null;
    const scrolls = live ? scrollsOf(section) : [];
    section.replaceChildren();
    add(section, events(all, hidden, project, data.newest.last_seq));
    if (live) {
      rescroll(scrolls);
      if (focused && document.activeElement?.id !== focused) {
        document.getElementById(focused)?.focus({ preventScroll: true });
      }
    }
  };
  draw();
  // Draw the section again; false when the page shows another view by now.
  kept.draw = () => {
    if (!section.isConnected) return false;
    draw();
    return true;
  };
  root.append(section);
}

// The section: its head with the controls, the chain line, the table and the
// button for older events. `total` is the count of events in the record when
// the events shown were read.
function events(all, hidden, project, total) {
  const offered = showHidden() ? all : all.filter((c) => !hidden.has(c.id));
  const controls = el("div", { class: "controls" },
    hidden.size ? hiddenSwitch(() => {
      if (!showHidden() && hidden.has(kept.chosen)) kept.chosen = null;
      reread();
    }) : null,
    caseFilter(offered));
  const head = el("div", { class: "section-head" }, el("h2", { id: "events" }, "Events"), controls);
  if (kept.query === null) return [head, el("p", { class: "none" }, "Reading the record…")];
  const shown = [...kept.events.values()].sort((a, b) => b.seq - a.seq);
  const chain = chainLine(project, shown.length, total);
  if (!shown.length) {
    const none = kept.chosen !== null ? "No event of this case." : "Every event is of a hidden case.";
    return [head, chain, el("p", { class: "none" }, none)];
  }
  // The cases an event is shown with: those the page shows.
  const casesOf = (e) => (kept.runs.get(e.seq) ?? []).filter((id) => showHidden() || !hidden.has(id));
  const opts = {
    opened: kept.opened,
    ref: (e) => {
      if (!e.id) return DASH;
      const first = casesOf(e)[0];
      return first ? el("a", { class: "mono id", href: `${caseHref(first)}#event-${e.seq}` }, e.id)
                   : el("span", { class: "mono id" }, e.id);
    },
    cases: (e) => {
      const ids = casesOf(e);
      if (!ids.length) return DASH;
      return ids.map((id, i) => [i ? " " : null, el("a", { class: "mono id", href: caseHref(id) }, id),
                                 hidden.has(id) ? hiddenTag() : null]);
    },
  };
  const caption = kept.chosen !== null ? `Events of ${kept.chosen}, newest first`
                                       : "Events of the record, newest first";
  return [head, chain,
    el("div", { class: "table-wrap", id: "events-table" },
      el("table", { class: "events across" }, el("caption", {}, caption),
        el("thead", {}, el("tr", {}, eventColumns(opts))),
        el("tbody", {}, eventRows(shown, opts)))),
    kept.more ? olderButton() : null];
}

// The `seq` to which the record's chain is verified, and how many of the
// events chosen are shown (with none shown, the sentence under it says why);
// with a problem, the notice the case page shows.
function chainLine(project, n, total) {
  if (project.problem) {
    return el("div", { class: "notice notice-error" }, icon("error"),
      el("div", {}, el("strong", {}, `The record's chain is verified to seq ${project.last_seq} only`),
         el("p", { class: "written" }, project.problem)));
  }
  const events = `${number(n)} ${n === 1 ? "event" : "events"}`;
  let said = ` The record has ${events}.`;
  if (!n) said = "";
  else if (kept.more) said = ` The newest ${events} are shown.`;
  else if (kept.chosen !== null) said = ` The case has ${events}.`;
  else if (n < total && !showHidden()) {
    said = ` ${number(n)} of its ${number(total)} events are shown; ` +
           "the others are of hidden cases.";
  }
  return el("p", { class: "about" }, "The record's chain is verified to seq ",
            el("span", { class: "mono" }, project.last_seq), ".", said);
}

function caseFilter(offered) {
  const select = el("select", { id: "case-filter" },
    el("option", { value: "", selected: kept.chosen === null }, "All cases"),
    offered.map((c) => el("option", { value: c.id, selected: kept.chosen === c.id },
                          `${c.id} · ${c.pack}`)));
  select.addEventListener("change", () => {
    kept.chosen = select.value || null;
    reread();
  });
  return el("div", { class: "field" },
    el("label", { for: "case-filter" }, "Case"),
    el("div", { class: "select" }, select, icon("chevron-down")));
}

// "Older events", as on the case page: while it reads it says so and keeps
// the focus; when the last page is in, the focus goes to the first row it
// loaded.
function olderButton() {
  const more = el("button", { type: "button", class: "ghost", id: "older-events" }, "Older events");
  more.addEventListener("click", async () => {
    if (more.getAttribute("aria-disabled") === "true") return;
    const [q, dropped] = [kept.query, kept.dropped];
    const oldest = Math.min(...kept.events.keys());
    more.setAttribute("aria-disabled", "true");
    more.textContent = "Reading older events…";
    try {
      const older = await page(q, oldest);
      if (kept.query === q && kept.dropped === dropped && older.record_epoch === kept.epoch) {
        for (const e of older.events) kept.events.set(e.seq, e);
        for (const [seq, runs] of Object.entries(older.runs)) kept.runs.set(Number(seq), runs);
        kept.more = older.more;
      }
    } catch {
      // The shell's poll says that the server does not answer.
    }
    const held = [null, document.body, more].includes(document.activeElement) ||
      document.activeElement.id === more.id;
    if (!kept.draw?.()) return;  // another page is shown by now
    if (!held || document.getElementById(more.id)) return;
    const first = Math.max(...[...kept.events.keys()].filter((seq) => seq < oldest));
    document.getElementById(`open-event-${first}`)?.focus({ preventScroll: true });
  });
  return more;
}
