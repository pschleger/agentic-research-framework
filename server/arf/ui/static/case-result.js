// Result: one row per instance of the run's tier, with the best verified
// score under the pack's own name for it. A row chooses the attempt that
// Evidence shows.

import { DASH, el, number, table, tag, word } from "./dom.js";

// A parameter's value as the pack gives it.
function value(v) {
  if (Array.isArray(v)) return v.map(value).join(",");
  return v !== null && typeof v === "object" ? JSON.stringify(v) : String(v);
}

// What the score is: its name in the pack, which way is better, and how the
// instances' scores make the case's.
function scoring(r) {
  if (!r.score_name) return "The best verified result of each instance.";
  return ["The best verified result of each instance. Score: ",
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

export function result(view) {
  const { c, ui } = view;
  const r = c.result;
  const has = new Set(c.evidence.map((e) => e.attempt_id));
  const ready = new Set(c.ready.filter((x) => x.kind === "attempt").map((x) => x.id));
  const head = [el("h2", { id: "result-h" }, "Result"), el("p", { class: "about" }, scoring(r))];
  if (!r.rows.length) {
    return [...head, el("p", { class: "none" }, "No instance of this case has an attempt yet.")];
  }
  const rows = r.rows.map((row) => {
    const button = has.has(row.attempt_id) ? evidenceButton(view, row.attempt_id, "result") : null;
    const params = Object.entries(row.params ?? {});
    const states = Object.entries(row.attempt_states);
    let state = el("span", { class: "none" },
                   c.summary.state === "ended" ? "No attempt" : "No attempt yet");
    if (row.state) {
      state = el("div", { class: "tags" }, tag(row.state), ready.has(row.attempt_id) ? tag("ready") : null);
    } else if (states.length) {
      state = el("div", { class: "tags" }, states.map(([s, n]) => tag(s, `${n} ${word(s)}`)));
    }
    return {
      button,
      cls: row.attempt_id !== null && row.attempt_id === ui.selected ? "selected" : null,
      cells: [
        el("span", { class: "mono id" }, row.instance),
        params.length
          ? el("span", { class: "mono" }, params.map(([k, v]) => `${k} ${value(v)}`).join(" · "))
          : DASH,
        number(row.score),
        state,
        view.ref(row.attempt_id),
        row.route === null ? DASH : el("span", { class: "written" }, row.route),
        button ?? DASH,
      ],
    };
  });
  const columns = [{ label: "Instance" }, { label: "Parameters" },
                   { label: r.score_name ?? "Score", num: true }, { label: "State" },
                   { label: "Attempt" }, { label: "Route" }, { label: "Evidence" }];
  return [...head, table(columns, rows, "The best verified result of each instance", "result-table")];
}
