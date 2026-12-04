// Statistics: what each pack achieved and cost, with a row for all packs when
// there are several, and
// the tokens of the project's cases by role, as the Cost section of a case
// gives them. Every figure is the server's; the page only formats them and
// sums a role's tokens. Hidden cases are left out unless the switch shows them.

import { api } from "./api.js";
import { DASH, add, duration, el, moment, number, plain, table, tokens, unitsVerified,
         when } from "./dom.js";
import { kindName, kindsOf, total } from "./case-cost.js";
import { hiddenSwitch, showHidden } from "./hidden.js";

export function load() {
  return api(showHidden() ? "/api/statistics?hidden=1" : "/api/statistics");
}

// Read the view again: the switch changes what the server counts.
function reread() {
  document.dispatchEvent(new Event("arf-ui:show"));
}

function counted(n, one, many) {
  return number(n) + " " + (n === 1 ? one : many);
}

export function render(root, stats, project) {
  root.append(el("header", { class: "page-head" }, el("h1", {}, "Statistics")));
  const { packs, total: all, roles, hidden } = stats;
  if (!project.record || (!packs.length && !hidden)) {
    root.append(el("p", { class: "lede" }, "No case to count yet."));
    return;
  }
  if (packs.length) root.append(el("p", { class: "lede" }, lede(packs, all)));
  const section = el("section", { "aria-labelledby": "by-pack" },
    el("div", { class: "section-head" },
      el("h2", { id: "by-pack" }, "By pack"),
      hidden ? el("div", { class: "controls" }, hiddenSwitch(reread)) : null));
  if (!packs.length) {
    root.append(add(section, el("p", { class: "none" }, "No case to show. " + hidden + " hidden.")));
    return;
  }
  root.append(add(section, byPack(packs, all)));
  root.append(el("section", { "aria-labelledby": "by-role" },
    el("h2", { id: "by-role" }, "Tokens by role"),
    roles.length ? byRole(roles)
                 : el("p", { class: "none" }, "No usage is recorded for these cases yet.")));
}

// One sentence from the total row: the cases and packs counted, the instances
// covered of the instances run (the overview's word), or the units verified of
// the units taken where every case takes units from its pack's source, and
// the tokens used.
function lede(packs, all) {
  const done = [];
  if (all.units) {
    done.push("verified " + number(all.units.verified) + " of " +
              counted(all.units.taken, "unit", "units"));
  } else if (all.covered !== null && all.instances !== null) {
    done.push("covered " + number(all.covered) + " of " +
              counted(all.instances, "instance", "instances"));
  }
  if (all.tokens !== null) done.push("used " + tokens(all.tokens) + (all.tokens === 1 ? " token" : " tokens"));
  return counted(all.cases, "case", "cases") + " of " + counted(packs.length, "pack", "packs") +
    (done.length ? " " + done.join(" and ") : "") + ".";
}

// The instances covered, or the units verified of the units taken where
// every case of the row takes units from its pack's source.
function covered(row) {
  if (row.units) return [unitsVerified(row.units), el("div", { class: "meta" }, "units verified")];
  return row.covered === null || row.instances === null ? DASH
    : number(row.covered) + " / " + number(row.instances);
}

function packHref(name) {
  return "/?pack=" + encodeURIComponent(name);
}

// A row's figures after its first cell. Agent time without a usage record is
// a dash, as tokens are.
function figures(row) {
  return [
    [number(row.cases), row.running ? el("div", { class: "meta" }, number(row.running) + " running") : null],
    covered(row), number(row.accepted), number(row.dead_ends), number(row.defects),
    tokens(row.tokens), duration(row.agent_time_s),
    moment(row.first_at, when(row.first_at)), moment(row.last_at, when(row.last_at)),
  ];
}

function byPack(packs, all) {
  const columns = [
    { label: "Pack" }, { label: "Cases", num: true }, { label: "Covered", num: true },
    { label: "Accepted", num: true }, { label: "Dead ends", num: true },
    { label: "Defects", num: true }, { label: "Tokens", num: true },
    { label: "Agent time", num: true }, { label: "First activity" }, { label: "Last activity" },
  ];
  const rows = packs.map((row) => ({
    href: packHref(row.pack),
    cells: [el("a", { class: "row-link", href: packHref(row.pack) }, row.pack), ...figures(row)],
  }));
  // With one pack the total says nothing more; with several it is set apart
  // from them as a group is.
  const several = packs.length > 1;
  if (several) rows.push({ cls: "total", cells: ["All packs", ...figures(all)] });
  const caption = several ? "What each pack achieved and cost, and all packs together"
                          : "What the pack achieved and cost";
  return table(columns, rows, caption, "by-pack-table");
}

function byRole(roles) {
  const kinds = kindsOf(roles.map((r) => r.tokens));
  return table(
    [{ label: "Role" }, ...kinds.map((k) => ({ label: kindName(k), num: true })),
     { label: "Total", num: true }, { label: "Agent time", num: true }],
    roles.map((r) => [plain(r.role), ...kinds.map((k) => number(r.tokens[k] ?? 0)),
                      number(total(r.tokens, kinds)), duration(r.wall_clock_s)]),
    "Tokens by role", "by-role-table");
}
