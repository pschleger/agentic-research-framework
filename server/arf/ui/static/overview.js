// The overview: the project's running cases as cards, marked when an owner
// decision is the next step, and its completed cases as a table that filters
// by pack and sorts by end time or score. Hidden cases are left out unless
// the switch shows them.

import { DASH, el, figure, icon, moment, number, seconds, strip, table, tag, tokens,
         duration, unitsVerified, when } from "./dom.js";
import { hiddenSwitch, hiddenTag, showHidden } from "./hidden.js";

// The completed table's choices, kept across re-renders. The pack chosen is
// the address's (`/?pack=<name>`) when the overview is arrived at, and the
// address follows the owner's choice of pack.
const choice = { pack: null, key: "ended", reversed: false };

export function render(root, cases, project, arrived) {
  if (arrived) choice.pack = new URLSearchParams(location.search).get("pack");
  const { running, completed } = cases;
  root.append(el("header", { class: "page-head" },
    el("h1", {}, project.name),
    el("p", { class: "project-path mono" }, project.path)));
  if (!project.record) {
    root.append(empty("This project has no record yet.",
                      "Start a run with ", el("code", {}, "/arf:run"),
                      " in a Claude Code session. Its case appears here once the run is recorded."));
    return;
  }
  if (!running.length && !completed.length) {
    root.append(empty("The project's record holds no cases yet.",
                      "Start a run with ", el("code", {}, "/arf:run"),
                      " in a Claude Code session. Its case appears here once the run is recorded."));
    return;
  }
  const said = el("p", { class: "lede" });
  const say = () => said.replaceChildren(lede(running, completed));
  say();
  root.append(said);
  root.append(el("section", { "aria-labelledby": "running" },
    heading("running", "Running", running.length),
    running.length
      ? el("div", { class: "cards" }, running.map(card))
      : el("p", { class: "none" }, "No case is running.")));
  root.append(completedSection(completed, say));
}

// The completed cases the overview shows: hidden ones only with the switch on.
function shownOf(completed) {
  return showHidden() ? completed : completed.filter((c) => !c.hidden);
}

function empty(title, ...sentence) {
  return el("div", { class: "empty" }, el("h2", {}, title), el("p", {}, sentence));
}

// The opening sentence. Where every completed case is hidden, it says how
// many; otherwise the Completed section's switch tells of them.
function lede(running, completed) {
  const ready = running.filter((c) => c.ready.length).length;
  const waiting = ready ? `, ${ready} ready for your decision` : "";
  const now = running.length ? `${running.length} running${waiting}.` : "None running.";
  const shown = shownOf(completed).length;
  const hidden = completed.length - shown;
  const done = shown ? `${shown} completed.` : hidden ? `None completed (${hidden} hidden).` : "None completed.";
  return `${now} ${done}`;
}

function heading(id, text, count) {
  return el("h2", { id }, text, " ", el("span", { class: "count" }, count));
}

function href(c) {
  return `/case/${encodeURIComponent(c.id)}`;
}

// The instances covered, or for a case that takes units from its pack's
// source, the units verified of the units taken.
function coverage(c) {
  if (c.units) return unitsVerified(c.units);
  return c.covered === null || c.instances === null ? DASH : `${c.covered} / ${c.instances}`;
}

// ---- running ------------------------------------------------------------------

function card(c) {
  return el("article", { class: "card" },
    el("div", { class: "card-head" },
      el("h3", {}, el("a", { class: "card-link", href: href(c) }, c.pack)),
      tag("running"),
      el("span", { class: "id mono" }, c.id)),
    el("p", { class: "sub" },
      `tier ${c.tier} · ${c.mode} mode · started `, moment(c.started_at)),
    c.ready.length ? readyMark(c.ready) : null,
    el("div", { class: "figs" },
      figure(number(c.score), c.score_name ? `score so far · ${c.score_name}` : "score so far"),
      figure(coverage(c), c.units ? "units verified" : "instances covered"),
      figure(tokens(c.tokens), "tokens"),
      figure(number(c.agents_at_work), "agents at work")),
    c.pack_missing ? el("p", { class: "meta" }, missingPack(c)) : null,
    strip(c.attempt_states, true));
}

function missingPack(c) {
  return `The project holds no copy of the pack ${c.pack}, so no score or coverage is computed.`;
}

// What awaits the owner on a case: each ready item as the record states it.
function readyMark(ready) {
  return el("div", { class: "notice notice-wait" },
    icon("warning"),
    el("div", {},
      el("strong", {}, "Ready for your decision"),
      ready.length === 1
        ? el("p", {}, ready[0].text)
        : el("ul", {}, ready.map((r) => el("li", {}, r.text))),
      el("p", {}, "Decide in the session.")));
}

// ---- completed ----------------------------------------------------------------

function byEnd(a, b) {
  return (b.ended_at ?? "").localeCompare(a.ended_at ?? "");
}

// Best score first: by each pack's direction, cases without a score last,
// cases of different packs or directions kept apart by pack.
function byScore(a, b) {
  if ((a.score === null) !== (b.score === null)) return a.score === null ? 1 : -1;
  if (a.score === null || a.pack !== b.pack || a.better !== b.better) {
    return a.pack.localeCompare(b.pack) || byEnd(a, b);
  }
  const d = a.better === "lower" ? a.score - b.score : b.score - a.score;
  return d || byEnd(a, b);
}

// The order of the score column as a table states it: by number when every
// shown case counts the same way, else an order of its own.
function scoreOrder(shown) {
  const ways = new Set(shown.map((c) => `${c.pack} ${c.better}`));
  if (ways.size !== 1) return "other";
  const bestFirst = shown[0].better === "lower" ? "ascending" : "descending";
  if (!choice.reversed) return bestFirst;
  return bestFirst === "ascending" ? "descending" : "ascending";
}

function outcome(c) {
  const marks = [];
  if (c.accepted) marks.push(tag("accepted", `${c.accepted} accepted`));
  if (c.defects) marks.push(tag("defect", `${c.defects} ${c.defects === 1 ? "defect" : "defects"}`));
  if (!marks.length) marks.push(tag("ended", "Nothing accepted"));
  return el("div", { class: "tags" }, marks);
}

function row(c, named) {
  return {
    href: href(c),
    cells: [
      [el("a", { href: href(c), class: "row-link" }, c.pack),
       c.hidden ? hiddenTag() : null,
       el("div", { class: "meta ids" }, el("span", { class: "mono" }, c.id),
          ` · tier ${c.tier} · ${c.mode} mode`),
       c.pack_missing ? el("div", { class: "meta" }, missingPack(c)) : null],
      outcome(c),
      [number(c.score),
       !named && c.score_name ? el("div", { class: "meta" }, c.score_name) : null],
      [coverage(c), c.units ? el("div", { class: "meta" }, "units verified") : null],
      strip(c.attempt_states),
      duration(seconds(c.started_at, c.ended_at)),
      tokens(c.tokens),
      moment(c.ended_at, when(c.ended_at)),
    ],
  };
}

// The completed table under its head. `toggled` is called when the switch
// for hidden cases changes what is shown.
function completedSection(completed, toggled) {
  const section = el("section", { "aria-labelledby": "completed" });
  const hidden = completed.filter((c) => c.hidden).length;
  const draw = () => {
    const visible = shownOf(completed);
    const packs = [...new Set(visible.map((c) => c.pack))].sort();
    if (!packs.includes(choice.pack)) choice.pack = null;
    const shown = visible.filter((c) => choice.pack === null || c.pack === choice.pack)
      .sort(choice.key === "score" ? byScore : byEnd);
    if (choice.reversed) shown.reverse();
    const sortBy = (key) => () => {
      choice.reversed = choice.key === key ? !choice.reversed : false;
      choice.key = key;
      draw();
    };
    // The score column is headed by the pack's own name for its score when
    // every shown case shares it.
    const names = new Set(shown.map((c) => c.score_name));
    const named = names.size === 1 && shown[0].score_name;
    const columns = [
      { label: "Case" }, { label: "Outcome" },
      { label: named || "Score", num: true, id: "sort-score", onSort: sortBy("score"),
        sort: choice.key === "score" ? scoreOrder(shown) : "none" },
      { label: "Covered", num: true }, { label: "Attempts" },
      { label: "Duration", num: true }, { label: "Tokens", num: true },
      { label: "Ended", id: "sort-ended", onSort: sortBy("ended"),
        sort: choice.key !== "ended" ? "none" : choice.reversed ? "ascending" : "descending" },
    ];
    const focused = section.contains(document.activeElement) ? document.activeElement.id : null;
    let body = el("p", { class: "none" }, "No case has ended yet.");
    if (visible.length) body = table(columns, shown.map((c) => row(c, named)), "Completed cases");
    else if (hidden) body = el("p", { class: "none" }, `No case to show. ${hidden} hidden.`);
    section.replaceChildren(
      el("div", { class: "section-head" },
        heading("completed", "Completed", shown.length),
        hidden || visible.length
          ? el("div", { class: "controls" },
               hidden ? hiddenSwitch(() => { draw(); toggled(); }) : null,
               visible.length ? packFilter(packs, draw) : null)
          : null),
      body);
    if (focused) section.querySelector(`#${focused}`)?.focus();
  };
  draw();
  return section;
}

function packFilter(packs, draw) {
  const select = el("select", { id: "pack-filter" },
    el("option", { value: "", selected: choice.pack === null }, "All packs"),
    packs.map((p) => el("option", { value: p, selected: choice.pack === p }, p)));
  select.addEventListener("change", () => {
    choice.pack = select.value || null;
    const query = choice.pack === null ? "" : `?pack=${encodeURIComponent(choice.pack)}`;
    history.replaceState(history.state, "", location.pathname + query);
    // The shell learns the address the view now stands at.
    document.dispatchEvent(new Event("arf-ui:replaced"));
    draw();
  });
  return el("div", { class: "field" },
    el("label", { for: "pack-filter" }, "Pack"),
    el("div", { class: "select" }, select, icon("chevron-down")));
}
