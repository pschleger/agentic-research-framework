// The record's events as a short table, newest first, each row opening to the
// event's JSON: the table of a case's Record section and of the Activity
// area. `opts` is `{ opened, ref, cases }`: `opened` the `seq` of the rows
// open, kept across renders; `ref(event)` the cell naming the event's record;
// `cases(event)`, where given, the cell of a seventh column naming the
// event's cases.

import { DASH, el, icon, moment, plain, stamp, whenRowClicked } from "./dom.js";

// Take a newest page of events into `ui.events` (a Map by `seq`). A page that
// does not reach the events known replaces them, so the table never has a gap;
// `ui.more` says whether older events than those known remain. Return whether
// the events known were dropped.
export function know(ui, page) {
  const seqs = page.events.map((e) => e.seq);
  const reaches = !ui.events.size || !page.more ||
    Math.min(...seqs) <= Math.max(...ui.events.keys()) + 1;
  if (!reaches) ui.events.clear();
  const oldest = ui.events.size ? Math.min(...ui.events.keys()) : Infinity;
  for (const e of page.events) ui.events.set(e.seq, e);
  if (!seqs.length || Math.min(...seqs) <= oldest) ui.more = page.more;
  return !reaches;
}

// What an event did, in the record's own words.
function operation(e) {
  return [plain(e.op), e.op === "create" ? ` ${e.kind}` : "", e.to ? ` to ${plain(e.to)}` : ""].join("");
}

// The header cells, each classed by its column, which sets its width in a
// table whose columns are fixed.
export function eventColumns(opts) {
  return [
    el("th", { scope: "col", class: "tight" }, el("span", { class: "hidden" }, "JSON")),
    el("th", { scope: "col", class: "num seq" }, "Seq"),
    [["time", "Time"], ["actor", "Actor"], ["op", "Operation"], ["record", "Record"],
     opts.cases ? ["cases", "Case"] : null]
      .filter(Boolean).map(([column, label]) => el("th", { scope: "col", class: column }, label)),
  ];
}

// The rows of `events`, in the order given: each event's row and the row of
// its JSON beneath.
export function eventRows(events, opts) {
  const width = opts.cases ? 7 : 6;
  return events.map((e) => {
    const open = opts.opened.has(e.seq);
    const json = () => el("pre", { class: "written", id: `event-${e.seq}-json`, role: "group",
                                  tabindex: "0", "aria-label": `Event ${e.seq} as JSON` },
                          JSON.stringify(e, null, 2));
    const detail = el("tr", { class: "detail", id: `json-${e.seq}`, hidden: !open },
                      el("td", { colspan: width }, open ? json() : null));
    const toggle = el("button", { type: "button", class: "toggle", id: `open-event-${e.seq}`,
                                  "aria-expanded": String(open), "aria-controls": detail.id,
                                  "aria-label": `Event ${e.seq} as JSON` }, icon("chevron-right"));
    toggle.addEventListener("click", () => {
      const now = !opts.opened.has(e.seq);
      if (now) opts.opened.add(e.seq);
      else opts.opened.delete(e.seq);
      toggle.setAttribute("aria-expanded", String(now));
      detail.hidden = !now;
      if (now && !detail.firstChild.firstChild) detail.firstChild.append(json());
    });
    const row = el("tr", { id: `event-${e.seq}`, class: "opens" },
      el("td", { class: "tight" }, toggle),
      el("td", { class: "num" }, e.seq),
      el("td", {}, moment(e.at, stamp(e.at))),
      el("td", { class: "actor" }, e.actor?.id ?? DASH,
         e.actor?.role ? el("span", { class: "meta" }, ` · ${plain(e.actor.role)}`) : null),
      el("td", { class: "op" }, operation(e)),
      el("td", {}, opts.ref(e)),
      opts.cases ? el("td", { class: "cases" }, opts.cases(e)) : null);
    whenRowClicked(row, () => toggle.click());
    return [row, detail];
  });
}
