// Record: the case's events, newest first, each opening to its JSON; older
// events by the page; and the `seq` to which the record's chain is verified.

import { api } from "./api.js";
import { DASH, el, icon, moment, plain, stamp, whenRowClicked } from "./dom.js";

// Load the page of events before the oldest known.
export async function older(view) {
  const { ui, c } = view;
  const before = Math.min(...ui.events.keys());
  const page = await api(`/api/events?run=${encodeURIComponent(c.summary.id)}&before=${before}`);
  for (const e of page.events) ui.events.set(e.seq, e);
  ui.more = page.more;
}

// What an event did, in the record's own words.
function operation(e) {
  return [plain(e.op), e.op === "create" ? ` ${e.kind}` : "", e.to ? ` to ${plain(e.to)}` : ""].join("");
}

function eventRows(view, e) {
  const { ui } = view;
  const open = ui.opened.has(e.seq);
  const json = () => el("pre", { class: "written", id: `event-${e.seq}-json`, role: "group",
                                tabindex: "0", "aria-label": `Event ${e.seq} as JSON` },
                        JSON.stringify(e, null, 2));
  const detail = el("tr", { class: "detail", id: `json-${e.seq}`, hidden: !open },
                    el("td", { colspan: 6 }, open ? json() : null));
  const toggle = el("button", { type: "button", class: "toggle", id: `open-event-${e.seq}`,
                                "aria-expanded": String(open), "aria-controls": detail.id,
                                "aria-label": `Event ${e.seq} as JSON` }, icon("chevron-right"));
  toggle.addEventListener("click", () => {
    const now = !ui.opened.has(e.seq);
    if (now) ui.opened.add(e.seq);
    else ui.opened.delete(e.seq);
    toggle.setAttribute("aria-expanded", String(now));
    detail.hidden = !now;
    if (now && !detail.firstChild.firstChild) detail.firstChild.append(json());
  });
  const row = el("tr", { id: `event-${e.seq}`, class: "opens" },
    el("td", { class: "tight" }, toggle),
    el("td", { class: "num" }, e.seq),
    el("td", {}, moment(e.at, stamp(e.at))),
    el("td", {}, e.actor?.id ?? DASH,
       e.actor?.role ? el("span", { class: "meta" }, ` · ${plain(e.actor.role)}`) : null),
    el("td", {}, operation(e)),
    el("td", {}, view.ref(e.id, `event-${e.seq}`)));
  whenRowClicked(row, () => toggle.click());
  return [row, detail];
}

export function record(view) {
  const { c, ui } = view;
  const events = [...ui.events.values()].sort((a, b) => b.seq - a.seq);
  const head = el("h2", { id: "record-h" }, "Record");
  const chain = c.record.problem
    ? el("div", { class: "notice notice-error" }, icon("error"),
         el("div", {}, el("strong", {}, `The record's chain is verified to seq ${c.record.last_seq} only`),
            el("p", { class: "written" }, c.record.problem)))
    : el("p", { class: "about" }, "The record's chain is verified to seq ",
         el("span", { class: "mono" }, c.record.last_seq), ". ",
         ui.more ? `The newest ${events.length} events of the case are shown.`
                 : `The case has ${events.length} ${events.length === 1 ? "event" : "events"}.`);
  if (!events.length) {
    return [head, chain, el("p", { class: "none" }, "The record holds no event of this case.")];
  }
  const more = el("button", { type: "button", class: "ghost", id: "older-events" }, "Older events");
  // While it reads, the button says so and does nothing more; it is not
  // disabled, which would drop the focus from it.
  more.addEventListener("click", async () => {
    if (more.getAttribute("aria-disabled") === "true") return;
    const oldest = Math.min(...ui.events.keys());
    more.setAttribute("aria-disabled", "true");
    more.textContent = "Reading older events…";
    try {
      await older(view);
    } catch {
      // The shell's poll says that the server does not answer.
    }
    if (!view.shown()) return;
    // The focus was on this button unless the owner has moved it since.
    const held = [null, document.body, more].includes(document.activeElement) ||
      document.activeElement.id === more.id;
    view.draw("record");
    if (!held || document.getElementById(more.id)) return;
    // The button is gone with the last page: the focus goes to the first row it loaded.
    const first = Math.max(...[...ui.events.keys()].filter((seq) => seq < oldest));
    document.getElementById(`open-event-${first}`)?.focus({ preventScroll: true });
  });
  return [head, chain,
    el("div", { class: "table-wrap", id: "events-table" },
      el("table", { class: "events" }, el("caption", {}, "Events of the case, newest first"),
        el("thead", {}, el("tr", {},
          el("th", { scope: "col", class: "tight" }, el("span", { class: "hidden" }, "JSON")),
          el("th", { scope: "col", class: "num" }, "Seq"),
          ["Time", "Actor", "Operation", "Record"].map((label) => el("th", { scope: "col" }, label)))),
        el("tbody", {}, events.map((e) => eventRows(view, e))))),
    ui.more ? more : null];
}
