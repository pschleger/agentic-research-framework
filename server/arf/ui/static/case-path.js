// Path: every attempt of the case, dead ends included, under its target and
// grouped by instance, by time or by agent. An attempt opens in place to its
// timeline.

import { DASH, el, icon, moment, plain, seconds, duration, since, stamp, tag, tokens,
         whenRowClicked, word } from "./dom.js";
import { evidenceButton } from "./case-result.js";

const GROUPINGS = [["instance", "By instance"], ["time", "By time"], ["agent", "By agent"]];
const DEAD = ["refuted", "closed", "expired", "known"];

// The attempts in groups: `[label, attempts]`, the label null for one group.
function grouped(attempts, grouping) {
  if (grouping === "time") return [[null, attempts]];
  const groups = new Map();
  for (const a of attempts) {
    const key = grouping === "agent" ? a.holder ?? "No holder" : a.instance;
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(a);
  }
  return [...groups];
}

function counts(attempts) {
  const by = {};
  for (const a of attempts) by[a.state] = (by[a.state] ?? 0) + 1;
  return [`${attempts.length} ${attempts.length === 1 ? "attempt" : "attempts"}`,
          ...Object.entries(by).map(([s, n]) => `${n} ${word(s)}`)].join(" · ");
}

// Why a dead end ended, as the record gives it.
function why(a) {
  if (!DEAD.includes(a.state) || a.state === "known") return null;
  const lead = { refuted: "Refuted: ", closed: "Blocker: ", expired: "Expired: " }[a.state];
  return el("p", { class: "why written" },
            a.why === null ? "The record gives no reason." : [lead, a.why]);
}

function timeline(view, a) {
  const rows = a.timeline.map((step) => el("tr", {},
    el("td", { class: "num" }, view.seq(step.seq)),
    el("td", {}, moment(step.at, stamp(step.at))),
    el("td", {}, step.actor.id, el("span", { class: "meta" }, ` · ${plain(step.actor.role)}`)),
    el("td", {}, step.what,
       step.detail ? el("p", { class: "why written" }, step.detail) : null),
    el("td", {}, step.record_id === a.id ? DASH : view.ref(step.record_id))));
  return el("table", { class: "inner" },
    el("caption", {}, `Timeline of ${a.id}`),
    el("thead", {}, el("tr", {}, ["Seq", "Time", "Actor", "Step", "Record"].map((label, i) =>
      el("th", { scope: "col", class: i === 0 ? "num" : null }, label)))),
    el("tbody", {}, rows));
}

// An attempt's row and, under it, the row that holds its timeline.
function attemptRows(view, a, columns) {
  const { ui, c } = view;
  const open = ui.timelines.has(a.id);
  const detail = el("tr", { class: "detail", id: `timeline-${a.id}`, hidden: !open },
                    el("td", { colspan: columns.length }, open ? timeline(view, a) : null));
  const toggle = el("button", { type: "button", class: "toggle", id: `open-${a.id}`,
                                "aria-expanded": String(open), "aria-controls": detail.id,
                                "aria-label": `Timeline of ${a.id}` }, icon("chevron-right"));
  toggle.addEventListener("click", () => {
    const now = !ui.timelines.has(a.id);
    if (now) ui.timelines.add(a.id);
    else ui.timelines.delete(a.id);
    toggle.setAttribute("aria-expanded", String(now));
    detail.hidden = !now;
    if (now && !detail.firstChild.firstChild) detail.firstChild.append(timeline(view, a));
  });
  // An attempt that did not end before its case did took until the case ended.
  const end = a.ended_at ?? (c.summary.state === "ended" ? c.summary.ended_at : null);
  const spent = end ? duration(seconds(a.started_at, end)) : [since(a.started_at), " so far"];
  const cells = {
    toggle,
    state: tag(a.state),
    attempt: el("span", { class: "mono id" }, a.id),
    instance: el("span", { class: "mono id" }, a.instance),
    route: [el("span", { class: "written" }, a.route), why(a)],
    holder: a.holder ? el("span", { class: "id" }, a.holder) : DASH,
    time: spent,
    tokens: a.tokens ? tokens(a.tokens) : DASH,
    evidence: c.evidence.some((e) => e.attempt_id === a.id) ? evidenceButton(view, a.id, "path") : DASH,
  };
  const row = el("tr", { id: a.id, class: DEAD.includes(a.state) ? "opens dead" : "opens" },
    columns.map(([key, , num]) => el("td", { class: num ? "num" : key === "toggle" ? "tight" : null },
                                     cells[key])));
  whenRowClicked(row, () => toggle.click());
  return [row, detail];
}

function attemptsTable(view, target, attempts) {
  const { grouping } = view.ui;
  const columns = [["toggle", "Timeline"], ["state", "State"], ["attempt", "Attempt"],
                   ["instance", "Instance"], ["route", "Route"], ["holder", "Holder"],
                   ["time", "Time", true], ["tokens", "Tokens", true], ["evidence", "Evidence"]]
    .filter(([key]) => !(grouping === "instance" && key === "instance") &&
                       !(grouping === "agent" && key === "holder"));
  const head = el("tr", {}, columns.map(([key, label, num]) =>
    el("th", { scope: "col", class: num ? "num" : key === "toggle" ? "tight" : null },
       key === "toggle" ? el("span", { class: "hidden" }, label) : label)));
  const bodies = grouped(attempts, grouping).map(([label, group]) => el("tbody", {},
    label === null ? null : el("tr", { class: "group" },
      el("th", { colspan: columns.length, scope: "rowgroup" },
         el("span", { class: grouping === "instance" ? "mono" : null }, label),
         el("span", { class: "meta" }, counts(group)))),
    group.map((a) => attemptRows(view, a, columns))));
  return el("div", { class: "table-wrap", id: `attempts-${target.id}` },
    el("table", { class: "path" }, el("caption", {}, `Attempts on ${target.id}`),
       el("thead", {}, head), bodies));
}

function targetHead(view, target) {
  const branch = target.role !== "scoring";
  const waits = view.c.ready.some((r) => r.id === target.id);
  return el("div", { class: "target", id: target.id },
    el("div", { class: "target-name" },
      el("h3", {}, branch ? "Branch target " : "Scoring target ",
         el("span", { class: "mono" }, target.id)),
      el("div", { class: "tags" },
         branch || target.state !== "checker_frozen" ? tag(target.state) : null,
         waits ? tag("ready") : null)),
    el("p", { class: "written" }, target.statement),
    target.relation ? el("p", { class: "meta written" }, `Relation: ${target.relation}`) : null);
}

function switcher(view) {
  const { ui } = view;
  return el("div", { class: "switch", role: "group", "aria-label": "Group the attempts" },
    GROUPINGS.map(([key, label]) => {
      const button = el("button", { type: "button", id: `group-${key}`,
                                    "aria-pressed": String(ui.grouping === key) }, label);
      button.addEventListener("click", () => {
        ui.grouping = key;
        view.draw("path");
      });
      return button;
    }));
}

export function path(view) {
  const { c } = view;
  const total = c.path.reduce((n, t) => n + t.attempts.length, 0);
  return [
    el("div", { class: "section-head" },
      el("div", {},
        el("h2", { id: "path-h" }, "Path ", el("span", { class: "count" }, total)),
        el("p", { class: "about" }, "Every attempt, dead ends included.")),
      total ? switcher(view) : null),
    c.path.map(({ target, attempts }) => [
      targetHead(view, target),
      attempts.length
        ? attemptsTable(view, target, attempts)
        : el("p", { class: "none" }, "No attempt has been opened on this target yet."),
    ]),
  ];
}
