// Evidence: for the attempt chosen, the claim as written, the candidate, and
// the chain that backs it, in order: the frozen checker, the check runs, the
// reviews, the defects and the owner's acceptance.

import { el, icon, moment, number, plain, stamp } from "./dom.js";

function bytes(n) {
  return `${number(n)} ${n === 1 ? "byte" : "bytes"}`;
}

function candidate(e) {
  const k = e.candidate;
  if (k.sha256 === null) {
    return [el("p", { class: "none" }, "No candidate is recorded for this revision.")];
  }
  const hash = el("p", { class: "meta" }, "Candidate · ",
                  k.size === null ? null : `${bytes(k.size)} · `,
                  "sha256 ", el("span", { class: "mono hash" }, k.sha256));
  if (k.size === null) {
    return [hash, el("p", { class: "none" }, "The candidate's artifact is not in the project's store.")];
  }
  const open = el("a", { href: `/api/artifacts/${encodeURIComponent(k.sha256)}`,
                         target: "_blank", rel: "noopener" }, "Open the full artifact");
  if (k.text === null) {
    return [hash, el("p", {}, "The candidate is not text, so it is not shown here. ", open, ".")];
  }
  return [hash, el("pre", { class: "candidate", id: `candidate-${e.attempt_id}`, role: "group",
                            tabindex: "0", "aria-label": "Candidate" }, k.text),
          el("p", { class: "meta" },
             k.truncated ? `The first ${number(k.text.length)} characters are shown. ` : null, open, ".")];
}

// A link of the chain: an icon for how it stands, its title, and its details.
function link(kind, title, ...details) {
  return el("li", { class: `chain-${kind}` }, icon(kind === "bad" ? "error" : kind === "wait" ? "pending" : "check"),
            el("div", {}, el("p", { class: "t" }, title),
               details.filter(Boolean).map((d) => el("p", { class: "d" }, d))));
}

function at(iso) {
  return moment(iso, stamp(iso));
}

function chain(view, e) {
  const { c } = view;
  const links = [];
  if (e.checker) {
    const authors = e.checker.authors.length ? `drafts by ${e.checker.authors.join(" and ")}` : null;
    links.push(link("ok", "Checker frozen",
      [view.ref(e.checker.id), authors ? ` · ${authors}` : null,
       e.checker.frozen_at ? [" · ", at(e.checker.frozen_at)] : null],
      ["sha256 ", el("span", { class: "mono hash" }, e.checker.sha256)]));
  } else {
    links.push(link("wait", "No checker is frozen for this attempt's target"));
  }
  if (!e.checks.length) links.push(link("wait", "No check has run on this revision"));
  for (const k of e.checks) {
    links.push(link(k.verdict === "accepted" ? "ok" : "bad", `Check run: ${plain(k.verdict)}`,
      [view.ref(k.id),
       k.exit_code === null || k.exit_code === undefined ? null : ` · exit code ${k.exit_code}`,
       k.score === null || k.score === undefined ? null
         : [" · ", c.result.score_name ?? "score", " ", el("span", { class: "mono" }, number(k.score))],
       " · ", at(k.at)],
      el("span", { class: "written" }, k.scope)));
  }
  for (const r of e.reviews) {
    links.push(link(r.result === "pass" ? "ok" : "bad", `Review by ${r.referee_id}: ${plain(r.result)}`,
      [view.ref(r.id), " · assigned check: ", el("span", { class: "written" }, r.assigned_check),
       " · ", at(r.at)]));
  }
  for (const d of e.defects) {
    links.push(link("bad", `Defect on revision ${d.attempt_revision}`,
      el("span", { class: "written" }, d.root_cause),
      [view.ref(d.id), ` · caught at ${plain(d.stage_caught)} · `,
       d.reproduced ? "reproduced" : "not reproduced", " · ", at(d.at)]));
  }
  if (e.acceptance) {
    links.push(link("ok", e.acceptance.standing ? "Accepted under the owner's standing decision"
                                                : "Accepted by the owner",
      [view.ref(e.acceptance.decision_id), " · ", at(e.acceptance.at)]));
  } else if (c.ready.some((r) => r.id === e.attempt_id)) {
    links.push(link("wait", "Ready for your decision", "Decide in the session"));
  } else if (c.summary.state === "ended") {
    links.push(link("wait", "Not accepted", "The case ended with this attempt verified and not accepted."));
  } else {
    // Only the Result table says that another attempt is this instance's best.
    const other = c.result.rows.some((r) => r.instance === e.instance &&
      r.attempt_id !== null && r.attempt_id !== e.attempt_id);
    links.push(link("wait", "Not accepted",
      other ? "Another attempt holds the best verified result of this instance." : null));
  }
  return el("ol", { class: "chain" }, links);
}

export function evidence(view) {
  const { c, ui } = view;
  const head = el("h2", { id: "evidence-h", tabindex: "-1" }, "Evidence");
  const e = c.evidence.find((x) => x.attempt_id === ui.selected);
  if (!e) {
    return [head, el("p", { class: "none" },
      "Nothing is verified yet. Evidence appears here once a check has verified an attempt.")];
  }
  return [head,
    el("p", { class: "about" }, "Of ", view.ref(e.attempt_id), " for ",
       el("span", { class: "mono" }, e.instance),
       c.evidence.length > 1 ? `, one of ${c.evidence.length} verified attempts. Result and Path choose another.` : "."),
    el("div", { class: "two" },
      el("div", { class: "panel" },
        el("h3", { class: "claim written" }, e.claim),
        el("p", { class: "meta" }, `Claim by ${e.author}, revision ${e.revision}`),
        candidate(e)),
      el("div", { class: "panel" }, el("h3", {}, "What backs it"), chain(view, e)))];
}
