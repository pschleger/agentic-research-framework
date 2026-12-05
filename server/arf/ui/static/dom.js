// Building the page: elements whose text is only ever text, the marks every
// view shares (icons, tags, the attempts strip, figures, tables), and the
// formatters for numbers, durations and times.

// What stands where a value is missing.
export const DASH = "—";

// ---- elements --------------------------------------------------------------

// An element with `attrs` and `children`. A string or number child becomes a
// text node, so text is never parsed as HTML. `class` sets the class names;
// `style` and `on*` attributes are refused, since the page's
// Content-Security-Policy forbids them: style with classes, size through the
// CSSOM, listen with addEventListener.
export function el(tag, attrs, ...children) {
  return add(set(document.createElement(tag), attrs), ...children);
}

function set(node, attrs) {
  for (const [name, value] of Object.entries(attrs ?? {})) {
    if (name === "style" || /^on/i.test(name)) {
      throw new Error(`el() does not set ${name}: use a class or addEventListener`);
    }
    if (value === null || value === undefined || value === false) continue;
    node.setAttribute(name, value === true ? "" : String(value));
  }
  return node;
}

// `node` with `children` appended: nodes as they are, anything else as text.
export function add(node, ...children) {
  for (const child of children.flat(Infinity)) {
    if (child === null || child === undefined || child === false) continue;
    node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return node;
}

// ---- icons -----------------------------------------------------------------

const SVG = "http://www.w3.org/2000/svg";

// Each icon as the paths of a 16 px square, drawn in one stroke weight.
const ICONS = {
  warning: ["M8 2.25 14.5 13.5h-13Z", "M8 6.5v3.25", "M8 11.75v.01"],
  error: ["M8 1.75a6.25 6.25 0 1 0 0 12.5a6.25 6.25 0 1 0 0-12.5Z", "M8 4.75v4", "M8 11.25v.01"],
  "arrow-down": ["M8 3v10", "M4 9l4 4 4-4"],
  "arrow-up": ["M8 13V3", "M4 7l4-4 4 4"],
  "arrow-left": ["M13 8H3", "M7 4 3 8l4 4"],
  arrows: ["M5 13V3", "M2.5 5.5 5 3l2.5 2.5", "M11 3v10", "M8.5 10.5 11 13l2.5-2.5"],
  "chevron-down": ["M3.5 6 8 10.5 12.5 6"],
  "chevron-right": ["M6 3.5 10.5 8 6 12.5"],
  check: ["M8 1.75a6.25 6.25 0 1 0 0 12.5a6.25 6.25 0 1 0 0-12.5Z", "M5.25 8.25 7.25 10.25 10.75 6"],
  pending: ["M8 1.75a6.25 6.25 0 1 0 0 12.5a6.25 6.25 0 1 0 0-12.5Z"],
};

// The icon `name`, hidden from assistive technology: the words beside an icon
// say what it means.
export function icon(name) {
  const svg = document.createElementNS(SVG, "svg");
  set(svg, { class: `icon icon-${name}`, viewBox: "0 0 16 16", "aria-hidden": "true",
             focusable: "false" });
  for (const d of ICONS[name]) {
    const path = document.createElementNS(SVG, "path");
    path.setAttribute("d", d);
    svg.append(path);
  }
  return svg;
}

// ---- states ------------------------------------------------------------------

// Each state's word and tone. Tones follow Carbon's tag colours. A unit's
// states take the tones of the attempt states they stand nearest: held is at
// work, published is done, handed back and lapsed end as closed and expired
// do, and withdrawn, the source's own doing, is neutral.
const STATES = {
  held: ["Working", "work"],
  published: ["Published", "ok"],
  handed_back: ["Handed back", "dead"],
  withdrawn: ["Withdrawn", "idle"],
  lapsed: ["Lapsed", "dead"],
  stopped: ["Stopped", "idle"],
  accepted: ["Accepted", "ok"],
  verified: ["Verified", "ok"],
  in_review: ["In review", "work"],
  candidate: ["Candidate", "work"],
  open: ["Open", "idle"],
  refuted: ["Refuted", "bad"],
  known: ["Known", "known"],
  closed: ["Closed", "dead"],
  expired: ["Expired", "dead"],
  ready: ["Ready for your decision", "wait"],
  running: ["Running", "work"],
  ended: ["Ended", "idle"],
  defect: ["Defect", "bad"],
  missing: ["Missing", "bad"],
};

// The order of states in a strip built from counts, and in every legend.
const STRIP_ORDER = ["accepted", "verified", "in_review", "candidate", "open",
                     "refuted", "known", "closed", "expired"];

// Above this many attempts the strip's cells are drawn without gaps.
const STRIP_DENSE = 64;

// A name of the record's, such as a state, a role or an operation, as words.
export function plain(name) {
  return String(name).replaceAll("_", " ");
}

// The word for `state`, in lower case for running text.
export function word(state) {
  return (STATES[state]?.[0] ?? plain(state)).toLowerCase();
}

// A tag for `state`, coloured by its tone and carrying `text` (by default the
// state's word), so the state is never shown by colour alone.
export function tag(state, text) {
  const [label, tone] = STATES[state] ?? [plain(state), "idle"];
  return el("span", { class: `tag tag-${tone}` },
            tone === "wait" ? icon("warning") : null, text ?? label);
}

// A run's attempts: a strip of one cell per attempt, coloured by state, and a
// legend giving the count and the word of each state present. `attempts` is
// the attempts' states in record order, or the count of attempts by state;
// from counts the cells stand grouped by state. With `lead` the cells are
// larger: the strip is the first thing read where it stands.
export function strip(attempts, lead = false) {
  const counts = {};
  let states;
  if (Array.isArray(attempts)) {
    states = attempts;
    for (const s of states) counts[s] = (counts[s] ?? 0) + 1;
  } else {
    for (const [s, n] of Object.entries(attempts ?? {})) if (n > 0) counts[s] = n;
    states = present(counts).flatMap((s) => Array(counts[s]).fill(s));
  }
  if (!states.length) return el("div", { class: "attempts" }, el("p", { class: "meta" }, "No attempts yet"));
  const cls = ["strip", states.length > STRIP_DENSE ? "strip-dense" : null, lead ? "strip-lead" : null];
  const cells = el("div", { class: cls.filter(Boolean).join(" "), "aria-hidden": "true" },
                   states.map((s) => el("i", { class: swatch(s) })));
  const legend = el("ul", { class: "legend", "aria-label": "Attempts by state" },
                    present(counts).map((s) =>
                      el("li", {}, el("i", { class: swatch(s), "aria-hidden": "true" }),
                         `${counts[s]} ${word(s)}`)));
  return el("div", { class: "attempts" }, cells, legend);
}

function present(counts) {
  const known = STRIP_ORDER.filter((s) => counts[s]);
  return [...known, ...Object.keys(counts).filter((s) => !known.includes(s))];
}

function swatch(state) {
  return STRIP_ORDER.includes(state) ? `s-${state}` : "s-other";
}

// The units verified of the units taken, for a run (or the runs) that take
// their units from a pack's source: `units` as the server gives it. It
// stands where the instances covered stand for a run whose tier lists them.
export function unitsVerified(units) {
  return `${number(units.verified)} / ${number(units.taken)}`;
}

// A figure: a large value over its label. A missing value shows a dash. With
// `href` the figure is a link to what backs it.
export function figure(value, label, href) {
  return el(href ? "a" : "div", { class: "fig", href },
            el("div", { class: "v" }, value ?? DASH),
            el("div", { class: "k" }, label));
}

// The direction a sorted column's arrow points, and what the header's button
// says it will do.
const SORTS = { ascending: "arrow-up", descending: "arrow-down", other: "arrow-down", none: "arrows" };

// A data table. Each of `columns` is `{label, num, head, sort, onSort, id}`: a
// `num` column is right-aligned and set in tabular figures; a `head` column's
// cells are the headers of their rows; a column with `onSort`
// has a header that sorts by it when pressed, `sort` being its present order
// ("ascending", "descending", "other" or "none"). A label may be nodes. Each
// row is an array of cells, or `{cells, href, button, id, cls}`: `id` and
// `cls` are the row's own, and a row with `href` or `button` acts when
// clicked anywhere, as the link to `href` in its cells or the `button` does:
// those are the way in for the keyboard and for screen readers. `caption`
// names the table to assistive technology; `id` names the box the table
// scrolls in, so a render keeps its scroll.
export function table(columns, rows, caption, id) {
  const head = el("tr", {}, columns.map((c) => {
    const th = el("th", { scope: "col", class: c.num ? "num" : null,
                          "aria-sort": c.onSort ? c.sort ?? "none" : null });
    if (!c.onSort) return add(th, c.label);
    const button = el("button", { type: "button", class: "sort", id: c.id },
                      el("span", {}, c.label), icon(SORTS[c.sort ?? "none"]));
    button.addEventListener("click", c.onSort);
    return add(th, button);
  }));
  const body = el("tbody");
  for (const row of rows) {
    const cells = Array.isArray(row) ? row : row.cells;
    const tr = el("tr", { id: row.id, class: row.cls }, cells.map((cell, i) =>
      el(columns[i]?.head ? "th" : "td",
         { scope: columns[i]?.head ? "row" : null, class: columns[i]?.num ? "num" : null }, cell)));
    if (row.href || row.button) {
      tr.classList.add("opens");
      whenRowClicked(tr, () => (row.button ?? [...tr.querySelectorAll("a[href]")]
        .find((a) => a.getAttribute("href") === row.href))?.click());
    }
    body.append(tr);
  }
  return el("div", { class: "table-wrap", id },
            el("table", {}, caption ? el("caption", {}, caption) : null,
               el("thead", {}, head), body));
}

// Do `act` when `tr` is clicked outside its links and buttons. Only a plain
// click counts: with a modifier key the link itself is the way to another tab
// or window, and a click that ends a selection of text selects.
export function whenRowClicked(tr, act) {
  tr.addEventListener("click", (event) => {
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    if (event.target.closest("a, button") || String(window.getSelection())) return;
    act();
  });
}

// How far each named box in `root` that scrolls on its own (a `pre`, a
// table's box) is scrolled: what `rescroll` gives back to the boxes of the
// same names after a render.
export function scrollsOf(root) {
  const scrolls = [];
  for (const node of root.querySelectorAll("pre[id], .table-wrap[id]")) {
    if (node.scrollTop || node.scrollLeft) scrolls.push([node.id, node.scrollTop, node.scrollLeft]);
  }
  return scrolls;
}

export function rescroll(scrolls) {
  for (const [id, top, left] of scrolls) {
    const node = document.getElementById(id);
    if (node) {
      node.scrollTop = top;
      node.scrollLeft = left;
    }
  }
}

// ---- formatters ----------------------------------------------------------------

// A number as the page shows it: whole numbers as they are, others to at
// most three decimals. Null shows a dash.
export function number(n) {
  if (n === null || n === undefined) return DASH;
  return n.toLocaleString("en", { maximumFractionDigits: 3 });
}

// A token count: "312", "312 k", "1.84 M".
export function tokens(n) {
  if (n === null || n === undefined) return DASH;
  const three = (x) => String(Number(x.toPrecision(3)));
  if (Math.abs(n) >= 999500) return `${three(n / 1e6)} M`;
  if (Math.abs(n) >= 1000) return `${three(n / 1e3)} k`;
  return String(n);
}

// A size on disk: "812 B", "4.2 kB", "1.3 MB", "2 GB". Null shows a dash.
const SIZES = ["B", "kB", "MB", "GB"];

export function bytes(n) {
  if (n === null || n === undefined) return DASH;
  let i = 0;
  let size = n;
  while (i < SIZES.length - 1 && Math.round(size * 10) / 10 >= 1000) {
    size /= 1000;
    i += 1;
  }
  return `${size.toLocaleString("en", { maximumFractionDigits: i ? 1 : 0 })} ${SIZES[i]}`;
}

// A span of time: "40 s", "48 min", "2 h 04 min", "3 d 5 h".
export function duration(seconds) {
  if (seconds === null || seconds === undefined || Number.isNaN(seconds)) return DASH;
  const s = Math.max(0, Math.round(seconds));
  if (s < 60) return `${s} s`;
  const minutes = Math.floor(s / 60);
  if (minutes < 60) return `${minutes} min`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `${hours} h ${String(minutes % 60).padStart(2, "0")} min`;
  return `${Math.floor(hours / 24)} d ${hours % 24} h`;
}

// The seconds from `fromIso` to `toIso` (by default now); null when either
// is not a time.
export function seconds(fromIso, toIso) {
  if (!fromIso) return null;
  const end = toIso ? Date.parse(toIso) : Date.now();
  const span = (end - Date.parse(fromIso)) / 1000;
  return Number.isNaN(span) ? null : span;
}

// How long ago `iso` was: "under a minute ago", "31 min ago".
export function ago(iso) {
  const s = seconds(iso);
  if (s === null) return DASH;
  return s < 60 ? "under a minute ago" : `${duration(s)} ago`;
}

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
                "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

// A moment in local time: "30 Nov, 18:40", with the year when it is not this
// year's.
export function when(iso) {
  const d = new Date(iso ?? NaN);
  if (Number.isNaN(d.getTime())) return DASH;
  const year = d.getFullYear() === new Date().getFullYear() ? "" : ` ${d.getFullYear()}`;
  const time = `${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`;
  return `${d.getDate()} ${MONTHS[d.getMonth()]}${year}, ${time}`;
}

// A moment in local time to the second: "30 Nov, 18:40:07".
export function stamp(iso) {
  const d = new Date(iso ?? NaN);
  if (Number.isNaN(d.getTime())) return DASH;
  return `${when(iso)}:${String(d.getSeconds()).padStart(2, "0")}`;
}

// The time since `iso`, kept current by the page.
export function since(iso) {
  if (!iso || Number.isNaN(Date.parse(iso))) return DASH;
  return el("span", { "data-since": iso }, duration(seconds(iso)));
}

// `iso` as a time element showing `text`: `ago(iso)`, kept current by the
// page, when `text` is left out.
export function moment(iso, text) {
  if (!iso || Number.isNaN(Date.parse(iso))) return DASH;
  return el("time", { datetime: iso, title: when(iso), "data-ago": text === undefined ? iso : null },
            text ?? ago(iso));
}
