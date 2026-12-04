// Result: one row per instance of the run's tier, with the best verified
// score under the pack's own name for it. A row chooses the attempt that
// Evidence shows. For a run that takes its units from its pack's source, a
// row is a unit the run took, with how it stands, why it ended unpublished,
// and the publication of its result.

import { DASH, el, moment, number, table, tag, when, word } from "./dom.js";

// The characters of a publication's reference the row shows; a longer one
// is shortened, and given whole as the element's title. A link keeps its
// origin whole and at least the last REFERENCE_TAIL characters of the rest.
const REFERENCE_SHOWN = 28;
const REFERENCE_TAIL = 10;

// A parameter's value as the pack gives it.
function value(v) {
  if (Array.isArray(v)) return v.map(value).join(",");
  return v !== null && typeof v === "object" ? JSON.stringify(v) : String(v);
}

// What the score is: its name in the pack, which way is better, and how the
// instances' scores make the case's.
function scoring(r, sourced) {
  const best = sourced ? "The best verified result of each unit the run took, how the unit stands, " +
                         "and the publication of its result."
                       : "The best verified result of each instance.";
  if (!r.score_name) return best;
  return [best, " Score: ",
          el("span", { class: "mono" }, r.score_name),
          r.better ? `, ${r.better} is better` : "",
          r.aggregate ? [", aggregate ", el("span", { class: "mono" }, r.aggregate)] : "", "."];
}

// The button that shows `attemptId` in Evidence. It carries `aria-current`
// when Evidence shows that attempt.
export function evidenceButton(view, attemptId, place) {
  const shown = view.ui.selected === attemptId;
  const button = el("button", { type: "button", class: "ghost", id: `${place}-evidence-${attemptId}`,
                                "aria-controls": "evidence", "aria-current": shown ? "true" : null },
                    shown ? "Shown in Evidence" : "Show evidence");
  button.addEventListener("click", () => view.select(attemptId, place !== "result"));
  return button;
}

// A shortened reference that is not a link: its start and its end about an
// ellipsis.
function shortened(text) {
  if (text.length <= REFERENCE_SHOWN) return text;
  const start = Math.ceil((REFERENCE_SHOWN - 1) / 2);
  return `${text.slice(0, start)}…${text.slice(text.length - (REFERENCE_SHOWN - 1 - start))}`;
}

// The address a reference links to, or null when it is not one a link may
// show. A reference is text from a pack's command, so a link shows where it
// goes: the reference, trimmed, is an https address without a user name or
// password, written as the browser writes it (only a bare origin may leave
// out its closing slash). Anything else is shown as text.
function linkable(given) {
  let url;
  try {
    url = new URL(given);
  } catch {
    return null;
  }
  if (url.protocol !== "https:" || url.username || url.password) return null;
  const bareOrigin = url.pathname === "/" && !url.search && !url.hash && `${given}/` === url.href;
  if (url.href !== given && !bareOrigin) return null;
  return url;
}

// A link's text: the reference whole when it is short; else its origin whole,
// so the host is always read in full, and the end of the rest after an
// ellipsis, where the line may break when the column is narrow.
function linkText(url, given) {
  if (given.length <= REFERENCE_SHOWN) return given;
  const rest = given.slice(url.origin.length);
  const kept = Math.max(REFERENCE_SHOWN - url.origin.length - 1, REFERENCE_TAIL);
  return rest.length <= kept ? given : [`${url.origin}…`, el("wbr"), rest.slice(rest.length - kept)];
}

// A unit's state as a tag with its word, and why it ended unpublished.
function unitState(row) {
  return [el("div", { class: "tags" }, tag(row.unit_state)),
          row.reason ? el("p", { class: "meta written" }, row.reason) : null];
}

// The publication of a unit's result: its reference, over its time. A
// reference that shows where it goes is a link that opens in a new tab,
// named by the whole reference; any other is text.
function publication(p) {
  if (!p) return DASH;
  let shown = el("span", { class: "none" }, "No reference");
  if (p.reference) {
    const given = p.reference.trim();
    const url = linkable(given);
    shown = url
      ? el("a", { class: "mono", href: url.href, target: "_blank", rel: "noopener noreferrer",
                  title: given, "aria-label": `${given} (opens in a new tab)` }, linkText(url, given))
      : el("span", { class: "mono written", title: p.reference }, shortened(p.reference));
  }
  return [shown, el("div", { class: "meta" }, moment(p.at, when(p.at)))];
}

export function result(view) {
  const { c, ui } = view;
  const r = c.result;
  const sourced = Boolean(c.summary.units);
  const has = new Set(c.evidence.map((e) => e.attempt_id));
  const ready = new Set(c.ready.filter((x) => x.kind === "attempt").map((x) => x.id));
  const head = [el("h2", { id: "result-h" }, "Result"), el("p", { class: "about" }, scoring(r, sourced))];
  if (!r.rows.length) {
    return [...head, el("p", { class: "none" }, sourced ? "The run has taken no unit yet."
                                                        : "No instance of this case has an attempt yet.")];
  }
  const rows = r.rows.map((row) => {
    const button = has.has(row.attempt_id) ? evidenceButton(view, row.attempt_id, "result") : null;
    const params = Object.entries(row.params ?? {});
    const states = Object.entries(row.attempt_states);
    // A run that has ended, or a unit settled, takes no further attempt.
    const settled = c.summary.state === "ended" || (sourced && row.unit_state !== "held");
    let state = el("span", { class: "none" }, settled ? "No attempt" : "No attempt yet");
    if (row.state) {
      state = el("div", { class: "tags" }, tag(row.state), ready.has(row.attempt_id) ? tag("ready") : null);
    } else if (states.length) {
      state = el("div", { class: "tags" }, states.map(([s, n]) => tag(s, `${n} ${word(s)}`)));
    }
    const cells = [
      el("span", { class: "mono id" }, row.instance),
      params.length
        ? el("span", { class: "mono" }, params.map(([k, v]) => `${k} ${value(v)}`).join(" · "))
        : DASH,
      number(row.score),
      state,
      view.ref(row.attempt_id),
      row.route === null ? DASH : el("span", { class: "written" }, row.route),
      button ?? DASH,
    ];
    if (sourced) {
      cells.splice(1, 0, unitState(row));
      cells.splice(7, 0, publication(row.publication));
    }
    return {
      button,
      cls: row.attempt_id !== null && row.attempt_id === ui.selected ? "selected" : null,
      cells,
    };
  });
  const columns = sourced
    ? [{ label: "Unit" }, { label: "State" }, { label: "Parameters" },
       { label: r.score_name ?? "Score", num: true }, { label: "Attempt state" },
       { label: "Attempt" }, { label: "Route" }, { label: "Publication" }, { label: "Evidence" }]
    : [{ label: "Instance" }, { label: "Parameters" },
       { label: r.score_name ?? "Score", num: true }, { label: "State" },
       { label: "Attempt" }, { label: "Route" }, { label: "Evidence" }];
  const caption = sourced ? "Each unit the run took, how it stands and its best verified result"
                          : "The best verified result of each instance";
  return [...head, table(columns, rows, caption, "result-table")];
}
