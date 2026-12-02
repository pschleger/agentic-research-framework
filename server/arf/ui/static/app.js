// The page's shell: the header with its areas and the instance's status, the
// router over the page's paths, the banners, and the poll that re-renders the
// view when the record grows.

import { el, add, ago, duration, icon, seconds } from "./dom.js";
import * as overview from "./overview.js";
import * as casePage from "./case.js";

const POLL_MS = 2000;
const RECONNECTING = "Reconnecting to the project's record…";
const NOT_SHOWN = "This page could not be shown.";

// ---- requests ------------------------------------------------------------------

export class RequestFailed extends Error {
  constructor(status, message) {
    super(message);
    this.status = status;
  }
}

// The JSON at `path`. A request the server refuses or does not answer throws
// RequestFailed with the server's own message when it gave one.
export async function api(path) {
  let response;
  try {
    response = await fetch(path, { headers: { Accept: "application/json" } });
  } catch {
    throw new RequestFailed(0, "The server does not answer. Start it again with arf-ui.");
  }
  let body = null;
  try {
    body = await response.json();
  } catch {
    body = null;
  }
  if (!response.ok) {
    throw new RequestFailed(response.status,
      body?.error ?? `The server answered with HTTP status ${response.status}.`);
  }
  return body;
}

// ---- views -----------------------------------------------------------------------

// A later area: its heading and the one sentence naming what it will hold.
function later(title, sentence) {
  return (root) => add(root, el("header", { class: "page-head" }, el("h1", {}, title)),
                       el("p", { class: "lede" }, sentence));
}

// Each view: the path it answers, its area, its title, how its data is read,
// how it renders (`render(root, data, project)`) and, for a view of one
// record, what it says when the record is not there.
export const ROUTES = [
  { path: /^\/$/, area: "cases", title: "Cases",
    load: () => api("/api/cases"), render: overview.render },
  { path: /^\/case\/([^/]+)$/, area: "cases", title: ([id]) => decodeURIComponent(id),
    load: ([id]) => api(`/api/cases/${id}`),
    render: casePage.render,
    missing: ([id]) => `There is no case ${decodeURIComponent(id)} in this project's record.` },
  { path: /^\/activity$/, area: "activity", title: "Activity",
    render: later("Activity", "This area will hold the event stream across runs, filterable " +
      "by run, agent, role and kind, and each entity's audit history from Cyoda.") },
  { path: /^\/statistics$/, area: "statistics", title: "Statistics",
    render: later("Statistics", "This area will hold tokens, timing, storage and outcome " +
      "rates across cases.") },
  { path: /^\/instance$/, area: "instance", title: "Instance",
    render: later("Instance", "This area will hold the instance's status, the entities " +
      "behind the event log, chain verification and the instance log.") },
];

const AREAS = [["cases", "Cases", "/"], ["activity", "Activity", "/activity"],
               ["statistics", "Statistics", "/statistics"], ["instance", "Instance", "/instance"]];

function match(pathname) {
  for (const route of ROUTES) {
    let found;
    try {
      found = route.path.exec(pathname);
      found?.slice(1).forEach(decodeURIComponent);
    } catch {
      found = null;  // a path that is not valid percent-encoding names nothing
    }
    if (found) return { route, params: found.slice(1) };
  }
  return null;
}

// ---- the shell ---------------------------------------------------------------------

// `failure` is what a request that failed said, `broken` whether a view
// could not render, `arrived` whether the path is newly come to and no render
// has yet started it at its top, `said` what the banners last showed.
const state = { project: null, lastSeq: null, failure: null, broken: false, arrived: false,
                shown: 0, said: "" };

const status = el("p", { class: "status mono" });
const areas = AREAS.map(([area, label, href]) => el("a", { href, "data-area": area }, label));
const banners = el("div", { class: "banners wrap", role: "status" });
const main = el("main", { class: "wrap", id: "main", tabindex: "-1" });

function shell() {
  const header = el("header", { class: "shell" },
    el("a", { class: "product", href: "/" }, "Research ledger"),
    el("nav", { "aria-label": "Areas" }, areas),
    status);
  document.body.replaceChildren(
    el("a", { class: "skip", href: "#main" }, "Skip to the content"), header, banners, main);
  markArea(match(location.pathname)?.route.area);
  loading();
}

// What stands in the page until the record has been read.
function loading() {
  main.setAttribute("aria-busy", "true");
  main.replaceChildren(
    el("p", { class: "lede" }, "Reading the project's record…"),
    el("div", { class: "cards", "aria-hidden": "true" },
       el("div", { class: "card skeleton" }), el("div", { class: "card skeleton" })));
}

// The instance's status as words: the store, the instance's state and the
// last `seq` of the record.
function renderStatus() {
  const p = state.project;
  let tone = p.problem ? "bad" : "ok";
  let words;
  if (p.store === "cyoda") {
    if (p.instance !== "running") tone = p.instance === "unavailable" ? "bad" : "idle";
    words = `Cyoda ${p.instance ?? "not running"}`;
  } else {
    words = `${p.store} store`;
  }
  if (!p.record) {
    tone = "idle";
    words = "no record";
  }
  status.replaceChildren(el("span", { class: `dot dot-${tone}`, "aria-hidden": "true" }),
                         p.record ? `${words} · seq ${p.last_seq}` : words);
}

function banner(kind, iconName, title, text) {
  return el("div", { class: `notice notice-${kind}` }, icon(iconName),
            el("div", {}, el("strong", {}, title), el("p", {}, text)));
}

// The banners that apply. The region is a live one, so its content is
// replaced only when what it says changes.
function renderBanners() {
  const shown = [];
  if (state.project?.problem) {
    shown.push(["error", "error", "The project's record has a problem", state.project.problem]);
  }
  if (state.broken) {
    shown.push(["error", "error", NOT_SHOWN,
                "Load the page again. The browser's console names the error."]);
  }
  if (state.failure) shown.push(["wait", "warning", RECONNECTING, state.failure]);
  const said = JSON.stringify(shown);
  if (said === state.said) return;
  state.said = said;
  banners.replaceChildren(...shown.map((b) => banner(...b)));
  // What sticks to the top of a view stands below the banners.
  document.documentElement.style.setProperty("--banners", `${banners.offsetHeight}px`);
}

function markArea(area) {
  for (const a of areas) {
    if (a.dataset.area === area) a.setAttribute("aria-current", "page");
    else a.removeAttribute("aria-current");
  }
}

// A request that failed means reconnecting. Any other error is the page's
// own: it is logged and said, and the last content stays.
function failed(error) {
  if (error instanceof RequestFailed) {
    state.failure = error.message;
  } else {
    console.error(error);
    state.broken = true;
    if (main.hasAttribute("aria-busy")) {  // nothing was shown yet
      main.removeAttribute("aria-busy");
      main.replaceChildren();
    }
  }
  renderBanners();
}

// What has the focus inside `root`, as a way to find its like after a render.
function focusOf(root) {
  const node = document.activeElement;
  if (!node || node === root || !root.contains(node)) return null;
  return { id: node.id, tag: node.tagName, href: node.getAttribute("href"), text: node.textContent };
}

function refocus(root, focused) {
  if (!focused) return;
  const like = focused.id
    ? root.querySelector(`#${CSS.escape(focused.id)}`)
    : [...root.querySelectorAll(focused.tag)].find((node) =>
        node.getAttribute("href") === focused.href && node.textContent === focused.text);
  like?.focus({ preventScroll: true });
}

// The first place with a name that the window shows in `root`, and how far
// down the window it stands: what a render keeps where it is while the content
// above it grows. Nothing when the page stands at its top.
function placeOf(root) {
  if (window.scrollY <= 0) return null;
  for (const node of root.querySelectorAll("[id]")) {
    if (!node.getClientRects().length) continue;
    const top = node.getBoundingClientRect().top;
    if (top >= 0) return { id: node.id, top };
  }
  return null;
}

function replace(place) {
  const node = place && document.getElementById(place.id);
  if (node?.getClientRects().length) window.scrollBy(0, node.getBoundingClientRect().top - place.top);
}

// Whether a control in the content is in use, or text in it is selected: a
// render would then close the control or drop the selection.
function inUse() {
  const active = document.activeElement;
  if (active && main.contains(active) && active.matches("select, input, textarea")) return true;
  const selection = window.getSelection();
  if (!selection || selection.isCollapsed) return false;
  return main.contains(selection.anchorNode) || main.contains(selection.focusNode);
}

// Read the project and the current view again and render both. A failed read
// leaves the last content in place under the reconnecting banner, and so does
// a view that cannot render, since the view is built aside and put in the
// page only when it is whole; a path the server does not know is said on the
// page. `arrived` says the path is newly come to: the next render then starts
// the page at its top, with the focus on the content.
async function show({ arrived = false } = {}) {
  const ticket = ++state.shown;
  state.arrived ||= arrived;
  const found = match(location.pathname);
  try {
    const project = await api("/api/project");
    let data = null;
    let missing = null;
    if (found?.route.load) {
      try {
        data = await found.route.load(found.params);
      } catch (error) {
        if (!(error instanceof RequestFailed) || ![400, 404].includes(error.status)) throw error;
        missing = error.status === 404 && found.route.missing
          ? found.route.missing(found.params) : error.message;
      }
    }
    if (ticket !== state.shown) return;
    state.project = project;
    state.lastSeq = project.last_seq;
    state.failure = null;
    renderStatus();
    renderBanners();
    markArea(found?.route.area);
    let title = "Not found";
    if (found && missing === null) {
      title = typeof found.route.title === "function"
        ? found.route.title(found.params) : found.route.title;
    }
    document.title = `${title} · ${project.name} · Research ledger`;
    const view = document.createDocumentFragment();
    if (!found || missing !== null) {
      add(view, el("header", { class: "page-head" }, el("h1", {}, "Not found")),
          el("p", { class: "lede" }, missing ?? `There is nothing at ${location.pathname}.`, " ",
             el("a", { href: "/" }, "See the cases"), "."));
    } else {
      found.route.render(view, data, project);
    }
    const focused = focusOf(main);
    const place = state.arrived ? null : placeOf(main);
    main.removeAttribute("aria-busy");
    main.replaceChildren(view);
    state.broken = false;
    renderBanners();
    if (state.arrived) {
      state.arrived = false;
      window.scrollTo(0, 0);
      main.focus({ preventScroll: true });
    } else {
      refocus(main, focused);
      replace(place);
    }
  } catch (error) {
    if (ticket === state.shown) failed(error);
  }
}

// Ask for the events after the last `seq` the page has shown, page by page
// while the answer has more, and show the view again when any arrived. While
// a control or a selection in the content is in use the view is left as it
// is; the events are then found again by the next poll.
async function poll() {
  try {
    if (state.lastSeq === null || state.failure) {
      await show();
    } else {
      let after = state.lastSeq;
      let grew = false;
      let answer;
      do {
        answer = await api(`/api/events?after=${after}`);
        if (!answer.events.length) break;
        grew = true;
        after = Math.max(after, ...answer.events.map((e) => e.seq));
      } while (answer.more);
      if ((grew || answer.last_seq < state.lastSeq) && !inUse()) await show();
    }
  } catch (error) {
    failed(error);
  }
  for (const node of document.querySelectorAll("[data-ago]")) {
    node.textContent = ago(node.dataset.ago);
  }
  for (const node of document.querySelectorAll("[data-since]")) {
    node.textContent = duration(seconds(node.dataset.since));
  }
  setTimeout(poll, POLL_MS);
}

// Follow a link to one of the page's own paths without reloading the page.
function follow(event) {
  if (event.defaultPrevented || event.button !== 0 ||
      event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
  const link = event.target.closest("a[href]");
  if (!link || link.target || link.hasAttribute("download")) return;
  const url = new URL(link.href);
  if (url.origin !== location.origin || !match(url.pathname)) return;
  if (url.hash) return;  // a place on this page, as the skip link's
  event.preventDefault();
  if (url.pathname !== location.pathname) history.pushState(null, "", url.pathname);
  shownPath = url.pathname;
  show({ arrived: true });
}

shell();
document.addEventListener("click", follow);
// Going back or forward between places on one page leaves the view as it is.
let shownPath = location.pathname;
window.addEventListener("popstate", () => {
  if (location.pathname === shownPath) return;
  shownPath = location.pathname;
  show({ arrived: true });
});
show().finally(() => setTimeout(poll, POLL_MS));
