// Decisions: each decision the owner gave, in order, with its question, the
// options offered, the answer as given, the action taken and its time; then
// what is ready for a decision now.

import { DASH, el, moment, plain, stamp, table, tag } from "./dom.js";

function asked(d) {
  return [el("p", { class: "written q" }, d.question),
          d.options.length
            ? el("p", { class: "meta written" }, "Options: ", d.options.join(" · ")) : null,
          d.shown ? el("p", { class: "meta written" }, "Shown: ", d.shown) : null];
}

export function decisions(view) {
  const { c } = view;
  const head = el("h2", { id: "decisions-h" }, "Decisions ",
                  el("span", { class: "count" }, c.decisions.length));
  if (!c.decisions.length && !c.ready.length) {
    return [head, el("p", { class: "none" }, "No decision is recorded for this case.")];
  }
  const rows = c.decisions.map((d) => ({
    id: d.id,
    cells: [moment(d.at, stamp(d.at)), asked(d), el("span", { class: "written" }, d.answer),
            plain(d.action), view.ref(d.subject),
            el("a", { class: "mono id", href: `#event-${d.seq}` }, d.id)],
  }));
  for (const r of c.ready) {
    rows.push({ cls: "ready",
                cells: [tag("ready"), el("p", { class: "q" }, r.text), "Decide in the session",
                        DASH, view.ref(r.id), DASH] });
  }
  const columns = [{ label: "Time" }, { label: "Question" }, { label: "Answer" },
                   { label: "Action" }, { label: "Subject" }, { label: "Decision" }];
  return [head, table(columns, rows, "Decisions of the case", "decisions-table")];
}
