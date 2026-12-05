---
name: Research ledger case UI
description: The record of a research run, laid out to be scanned, in IBM Carbon's Gray 10 theme.
colors:
  background: "#f4f4f4"
  layer: "#ffffff"
  layer-hover: "#e8e8e8"
  layer-accent: "#e0e0e0"
  layer-accent-hover: "#d1d1d1"
  layer-selected: "#e0e0e0"
  skeleton: "#e8e8e8"
  text-primary: "#161616"
  text-secondary: "#525252"
  text-on-color: "#ffffff"
  border-subtle: "#e0e0e0"
  border-strong: "#8d8d8d"
  border-selected: "#161616"
  link: "#0f62fe"
  link-hover: "#0043ce"
  focus: "#0f62fe"
  highlight: "#d0e2ff"
  ok-fill: "#a7f0ba"
  ok-ink: "#0e6027"
  work-fill: "#d0e2ff"
  work-ink: "#0043ce"
  bad-fill: "#ffd7d9"
  bad-ink: "#a2191f"
  wait-fill: "#fcf4d6"
  wait-ink: "#684e00"
  wait-line: "#8e6a00"
  idle-fill: "#e0e0e0"
  idle-ink: "#161616"
  dead-fill: "#525252"
  dead-ink: "#ffffff"
  known-fill: "#e8daff"
  known-ink: "#6929c4"
  error-fill: "#fff1f1"
  error-line: "#da1e28"
  strip-accepted: "#044317"
  strip-verified: "#198038"
  strip-in-review: "#002d9c"
  strip-candidate: "#0f62fe"
  strip-open: "#6f6f6f"
  strip-refuted: "#da1e28"
  strip-known: "#8a3ffc"
  strip-dead: "#393939"
  chain-ok: "#198038"
  kind-input: "#6929c4"
  kind-cache-read: "#0072c3"
  kind-cache-creation: "#005d5d"
  kind-output: "#9f1853"
  shell: "#161616"
  shell-text: "#c6c6c6"
  shell-current: "#ffffff"
  shell-hover: "#2c2c2c"
  shell-line: "#4589ff"
  shell-ok: "#42be65"
  shell-bad: "#ff8389"
  shell-idle: "#a8a8a8"
typography:
  display:
    fontFamily: "IBM Plex Sans, system-ui, -apple-system, Segoe UI, sans-serif"
    fontSize: "32px"
    fontWeight: 300
    lineHeight: "40px"
    letterSpacing: "0"
  figure:
    fontFamily: "IBM Plex Sans, system-ui, -apple-system, Segoe UI, sans-serif"
    fontSize: "28px"
    fontWeight: 300
    lineHeight: "36px"
    letterSpacing: "0"
    fontFeature: "tnum"
  headline:
    fontFamily: "IBM Plex Sans, system-ui, -apple-system, Segoe UI, sans-serif"
    fontSize: "20px"
    fontWeight: 400
    lineHeight: "28px"
    letterSpacing: "0"
  title:
    fontFamily: "IBM Plex Sans, system-ui, -apple-system, Segoe UI, sans-serif"
    fontSize: "16px"
    fontWeight: 600
    lineHeight: "22px"
    letterSpacing: "0"
  lede:
    fontFamily: "IBM Plex Sans, system-ui, -apple-system, Segoe UI, sans-serif"
    fontSize: "16px"
    fontWeight: 400
    lineHeight: "24px"
    letterSpacing: "0"
  body:
    fontFamily: "IBM Plex Sans, system-ui, -apple-system, Segoe UI, sans-serif"
    fontSize: "14px"
    fontWeight: 400
    lineHeight: "20px"
    letterSpacing: "0.16px"
  body-strong:
    fontFamily: "IBM Plex Sans, system-ui, -apple-system, Segoe UI, sans-serif"
    fontSize: "14px"
    fontWeight: 600
    lineHeight: "18px"
    letterSpacing: "0.16px"
  control:
    fontFamily: "IBM Plex Sans, system-ui, -apple-system, Segoe UI, sans-serif"
    fontSize: "14px"
    fontWeight: 400
    lineHeight: "18px"
    letterSpacing: "0.16px"
  label:
    fontFamily: "IBM Plex Sans, system-ui, -apple-system, Segoe UI, sans-serif"
    fontSize: "12px"
    fontWeight: 400
    lineHeight: "16px"
    letterSpacing: "0.32px"
  mono:
    fontFamily: "IBM Plex Mono, ui-monospace, Menlo, monospace"
    fontSize: "12px"
    fontWeight: 400
    lineHeight: "16px"
    letterSpacing: "0.32px"
  mono-figure:
    fontFamily: "IBM Plex Mono, ui-monospace, Menlo, monospace"
    fontSize: "14px"
    fontWeight: 400
    lineHeight: "20px"
    letterSpacing: "0"
    fontFeature: "tnum"
  mono-block:
    fontFamily: "IBM Plex Mono, ui-monospace, Menlo, monospace"
    fontSize: "12px"
    fontWeight: 400
    lineHeight: "18px"
    letterSpacing: "0.32px"
rounded:
  none: "0"
  tag: "12px"
spacing:
  "2": "2px"
  "4": "4px"
  "8": "8px"
  "12": "12px"
  "16": "16px"
  "24": "24px"
  "32": "32px"
  "40": "40px"
  "48": "48px"
  "96": "96px"
components:
  header-bar:
    backgroundColor: "{colors.shell}"
    textColor: "{colors.shell-text}"
    typography: "{typography.body}"
    height: "48px"
    padding: "0 32px"
  header-link:
    textColor: "{colors.shell-text}"
    padding: "0 16px"
    height: "48px"
  header-link-hover:
    backgroundColor: "{colors.shell-hover}"
    textColor: "{colors.shell-current}"
  header-link-current:
    textColor: "{colors.shell-current}"
  card:
    backgroundColor: "{colors.layer}"
    textColor: "{colors.text-primary}"
    rounded: "{rounded.none}"
    padding: "16px"
  card-hover:
    backgroundColor: "{colors.layer-hover}"
  card-skeleton:
    backgroundColor: "{colors.skeleton}"
    height: "232px"
  panel:
    backgroundColor: "{colors.layer}"
    rounded: "{rounded.none}"
    padding: "16px"
  table-header:
    backgroundColor: "{colors.layer-accent}"
    textColor: "{colors.text-primary}"
    typography: "{typography.body-strong}"
    height: "48px"
    padding: "0 16px"
  table-header-sort-hover:
    backgroundColor: "{colors.layer-accent-hover}"
  table-row:
    backgroundColor: "{colors.layer}"
    textColor: "{colors.text-primary}"
    typography: "{typography.body}"
    padding: "14px 16px 13px"
  table-row-hover:
    backgroundColor: "{colors.layer-hover}"
  table-row-selected:
    backgroundColor: "{colors.layer-selected}"
  table-row-ready:
    backgroundColor: "{colors.wait-fill}"
  table-row-at:
    backgroundColor: "{colors.highlight}"
  table-row-dead:
    backgroundColor: "{colors.background}"
  table-short-header:
    backgroundColor: "{colors.layer-accent}"
    typography: "{typography.body-strong}"
    height: "32px"
    padding: "0 16px"
  table-short-row:
    backgroundColor: "{colors.layer}"
    typography: "{typography.body}"
    padding: "6px 16px 5px"
  table-inner-header:
    backgroundColor: "{colors.background}"
    typography: "{typography.label}"
    height: "32px"
  table-inner-row:
    backgroundColor: "{colors.background}"
    typography: "{typography.body}"
    padding: "7px 16px 8px"
  table-row-total:
    backgroundColor: "{colors.layer}"
    textColor: "{colors.text-primary}"
    typography: "{typography.body}"
    padding: "14px 16px 13px"
  tag-ok:
    backgroundColor: "{colors.ok-fill}"
    textColor: "{colors.ok-ink}"
    typography: "{typography.label}"
    rounded: "{rounded.tag}"
    height: "24px"
    padding: "0 8px"
  tag-work:
    backgroundColor: "{colors.work-fill}"
    textColor: "{colors.work-ink}"
    typography: "{typography.label}"
    rounded: "{rounded.tag}"
    height: "24px"
    padding: "0 8px"
  tag-bad:
    backgroundColor: "{colors.bad-fill}"
    textColor: "{colors.bad-ink}"
    typography: "{typography.label}"
    rounded: "{rounded.tag}"
    height: "24px"
    padding: "0 8px"
  tag-wait:
    backgroundColor: "{colors.wait-fill}"
    textColor: "{colors.wait-ink}"
    typography: "{typography.label}"
    rounded: "{rounded.tag}"
    height: "24px"
    padding: "0 8px"
  tag-idle:
    backgroundColor: "{colors.idle-fill}"
    textColor: "{colors.idle-ink}"
    typography: "{typography.label}"
    rounded: "{rounded.tag}"
    height: "24px"
    padding: "0 8px"
  tag-dead:
    backgroundColor: "{colors.dead-fill}"
    textColor: "{colors.dead-ink}"
    typography: "{typography.label}"
    rounded: "{rounded.tag}"
    height: "24px"
    padding: "0 8px"
  tag-known:
    backgroundColor: "{colors.known-fill}"
    textColor: "{colors.known-ink}"
    typography: "{typography.label}"
    rounded: "{rounded.tag}"
    height: "24px"
    padding: "0 8px"
  attempts-strip:
    height: "12px"
  attempts-strip-lead:
    height: "20px"
  line-tab:
    textColor: "{colors.text-secondary}"
    typography: "{typography.body}"
    height: "40px"
    padding: "0 16px"
  line-tab-hover:
    textColor: "{colors.text-primary}"
  line-tab-current:
    textColor: "{colors.text-primary}"
  notice-wait:
    backgroundColor: "{colors.wait-fill}"
    textColor: "{colors.text-primary}"
    rounded: "{rounded.none}"
    padding: "12px 16px"
  notice-error:
    backgroundColor: "{colors.error-fill}"
    textColor: "{colors.text-primary}"
    rounded: "{rounded.none}"
    padding: "12px 16px"
  disclosure-toggle:
    textColor: "{colors.text-primary}"
    size: "48px"
  disclosure-toggle-short:
    textColor: "{colors.text-primary}"
    width: "32px"
    height: "31px"
  cost-bar:
    backgroundColor: "{colors.layer-accent}"
    height: "8px"
  select:
    backgroundColor: "{colors.layer}"
    textColor: "{colors.text-primary}"
    typography: "{typography.control}"
    rounded: "{rounded.none}"
    height: "32px"
    padding: "0 40px 0 16px"
  select-hover:
    backgroundColor: "{colors.layer-hover}"
  checkbox:
    textColor: "{colors.text-primary}"
    typography: "{typography.body}"
    height: "32px"
    padding: "0 8px"
  button-ghost:
    textColor: "{colors.link}"
    typography: "{typography.control}"
    rounded: "{rounded.none}"
    height: "32px"
    padding: "0 16px"
  button-ghost-hover:
    backgroundColor: "{colors.layer-hover}"
    textColor: "{colors.link-hover}"
  button-ghost-current:
    textColor: "{colors.text-primary}"
  switcher-button:
    textColor: "{colors.text-secondary}"
    typography: "{typography.control}"
    rounded: "{rounded.none}"
    height: "32px"
    padding: "0 16px"
  switcher-button-hover:
    backgroundColor: "{colors.layer-hover}"
    textColor: "{colors.text-primary}"
  switcher-button-pressed:
    backgroundColor: "{colors.text-primary}"
    textColor: "{colors.text-on-color}"
  code-block:
    backgroundColor: "{colors.background}"
    textColor: "{colors.text-primary}"
    typography: "{typography.mono-block}"
    padding: "16px"
---

# Design System: Research ledger case UI

## Overview

**Creative North Star: "The record, laid out to be scanned"**

The case UI lays a research run's record out to be scanned: ruled rows on a white layer over a gray ground, every figure set where the eye can run down a column, every claim one step from the row that backs it. The system is IBM Carbon's Gray 10 theme, with IBM Plex Sans for everything read and IBM Plex Mono for everything the record names or counts: ids, hashes, sequence numbers and figures in tables.

The page is dense and flat. Colour is spent on state and on the way forward (links, selection, focus), nowhere else. The one device that is the page's own is the attempts strip: a row of square cells, one per attempt, coloured by state, with a worded legend of counts. A case is read from its strip before any number is read.

Depth comes from three tones (ground, layer, accent) and 1 px rules. Motion is 110 ms of state feedback on hover, focus and disclosure, and nothing else. The page is built for windows 1280 and 1600 px wide, in a light theme only.

**Key Characteristics:**
- Gray ground, white layers, a near-black header bar; one blue for links, selection and focus.
- Square corners everywhere except the tag and the status dot.
- Tables carry the content; cards and panels are plain white layers without border or shadow.
- Every state is a tag with its word, or a strip cell with a worded legend.
- Sans for prose and labels, mono for the record's own names and numbers.
- All fonts, styles and scripts are served by the tool itself; nothing is inline.

## Colors

A neutral gray page on which blue means "go here" or "you are here", and every other hue names a state of the record.

### Primary
- **Link blue** (`link`, `focus`): links, the current line tab's underline, the 2 px focus outline, the label of a figure that leads to its section.
- **Darker link blue** (`link-hover`): a link under the pointer, and every link on a tinted row (hovered, selected, ready, addressed), where it keeps 4.5:1.
- **Pale blue** (`highlight`): text selection and the row an address points at.

### Secondary
State fills, each paired with its ink. A tag takes the fill as ground and the ink as text.
- **Green** (`ok-fill`, `ok-ink`): accepted, verified; a published unit.
- **Blue** (`work-fill`, `work-ink`): in review, candidate, running; a unit at work ("Working").
- **Red** (`bad-fill`, `bad-ink`): refuted, defect, a pack's source missing.
- **Yellow** (`wait-fill`, `wait-ink`, `wait-line`): ready for the owner's decision. The fill is near white, so it always carries the `wait-line` rule around it.
- **Gray** (`idle-fill`, `idle-ink`): open, ended, a withdrawn unit, a stopped run, and any state the page does not know; also the Hidden mark of a case, which is not a state of the record.
- **Dark gray** (`dead-fill`, `dead-ink`): closed, expired; a unit handed back or lapsed.
- **Purple** (`known-fill`, `known-ink`): known.
- **Error** (`error-fill`, `error-line`): the error notice and a broken link of the evidence chain.

### Tertiary
Solid marks, read against a layer and against its hover.
- **Strip cells** (`strip-accepted`, `strip-verified`, `strip-in-review`, `strip-candidate`, `strip-open`, `strip-refuted`, `strip-known`, `strip-dead`): one per attempt state, each at 3:1 or more on `layer` and on `layer-hover`, so a strip keeps its contrast on a hovered card or row. The two greens and the two blues are a dark and a mid step of one hue: the dark one is the later state (accepted over verified, in review over candidate).
- **Chain mark** (`chain-ok`): the icon of an evidence-chain link that holds.
- **Token kinds** (`kind-input`, `kind-cache-read`, `kind-cache-creation`, `kind-output`): Carbon's categorical colours for the stacked cost bar and its column swatches, each at 3:1 or more on the bar's `layer-accent` track; any other kind takes `strip-open`.

### Neutral
- **Ground** (`background`): the page; also the ground of code blocks, inner tables and dead-end rows, and the 8 px band that sets a later group or a total row apart.
- **Layer** (`layer`): cards, panels, tables, the select.
- **Layer hover** (`layer-hover`, `skeleton`): a card, row, select or ghost button under the pointer; the loading placeholder.
- **Layer accent** (`layer-accent`, `layer-accent-hover`, `layer-selected`): table headers, the empty track of a cost bar, inline code, the chosen row.
- **Text** (`text-primary`, `text-secondary`, `text-on-color`): primary for content and for the checkbox's box; secondary for labels, counts, metadata and explanatory lines; on-color for the pressed switcher button.
- **Rules** (`border-subtle`, `border-strong`, `border-selected`): subtle under every table row and under the line tabs; strong under the select and under a hovered tab; selected around the chosen row.
- **Header bar** (`shell`, `shell-text`, `shell-current`, `shell-hover`, `shell-line`, `shell-ok`, `shell-bad`, `shell-idle`): the bar; its links at rest; the product name, a hovered link, the current area and the focus outline; a hovered link's ground; the current area's line; the three status dots. The bar takes its colours from these tokens only, never from the page's.

### Named Rules
**The Word With Every Colour Rule.** No state is shown by colour alone. A tag carries its word, the strip carries a legend of counts and words, a status dot stands beside the status in words, a chain icon stands beside its title.

**The Fill And Ink Rule.** A state fill is only ever used with its own ink. Text-secondary and the darker link blue are the only other inks set on a tinted ground.

**The Blue Leads Rule.** The link blues mark where the owner can go and where they are. They are never a state except "in work" (the work tag, the in-review and candidate cells), and never decoration.

## Typography

**Display Font:** IBM Plex Sans (with system-ui, -apple-system, Segoe UI, sans-serif)
**Body Font:** IBM Plex Sans (same stack)
**Label/Mono Font:** IBM Plex Mono (with ui-monospace, Menlo, monospace)

**Character:** One sans family in three weights (300, 400, 600) and one mono in a single weight, all shipped with the page as Latin-1 woff2. Light weight is kept for the two large sizes; hierarchy below that is weight and colour, not size.

### Hierarchy
- **Display** (300, 32px/40px, tracking 0): the page's h1: the project's name on the overview, the pack's name on a case, the area's name on Activity, Statistics and Instance. The project's path stands 4 px under its name in Mono, text-secondary.
- **Figure** (300, 28px/36px, tabular numerals): the value of a figure, over a Label.
- **Headline** (400, 20px/28px): section headings (h2) and the claim in Evidence. A count beside a heading is the same size in text-secondary.
- **Title** (600, 16px/22px): h3, the card's name, a target's name, sub-tables.
- **Lede** (400, 16px/24px, max 72ch): the one-sentence state of the page under its head.
- **Body** (400, 14px/20px, tracking 0.16px): everything else. Explanatory lines under a heading are Body in text-secondary, max 96ch.
- **Body strong** (600, 14px/18px, tracking 0.16px): table headers, the link that opens a row, the current tab, titles inside a notice or chain.
- **Label** (400, 12px/16px, tracking 0.32px): tags, legends, figure labels, field labels, metadata lines.
- **Mono** (400, 12px/16px, tracking 0.32px): ids, hashes and paths in running text and metadata.
- **Mono figure** (400, 14px/20px, tabular numerals, word spacing -0.25em, on one line): numeric table cells, right-aligned; a size or a count set among words in a cell; inline code; an id that heads a group or a target.
- **Mono block** (400, 12px/18px, tracking 0.32px, tab size 4): candidates and event JSON.

### Named Rules
**The Record In Mono Rule.** What the record names or counts (ids, hashes, seq numbers, table figures) is mono; what the page says about it is sans. Units and words inside a numeric cell stay in the cell's mono; a metadata line under it returns to sans.

**The Sentence Case Rule.** Headings, labels, tags and column headers are sentence case at their natural tracking. Nothing is set in capitals.

## Layout

The page is a 48 px header bar over one centred column (max 1584 px, 32 px gutters), ending 96 px above the bottom. There are no breakpoints: the layout is fluid between 1280 and 1600 px, and a table wider than its place scrolls sideways in its own box.

Spacing follows Carbon's scale: 2, 4, 8, 12, 16, 24, 32, 40, 48, 96 px. A page head starts 32 px below the bar; a section heading has 40 px above and 16 px below; cards and panels pad 16 px and sit 16 px apart; figures stand 32 px apart; tags and legend entries 4 px.

- **Overview:** the project's name with its path beneath, a lede, running cases as cards two across, then the completed table with its controls (the checkbox for hidden cases, the pack select) at the right of the section head.
- **Case:** a back link, a head with name, tags and lead strip on the left and four figures on the right, a sticky row of line tabs, then six full-width sections in the order of the owner's questions. Evidence is two panels (1.55fr and 1fr). A hidden case says so in a Lede under its head, 24 px above the tabs; a stopped case (one whose source told it to take no more units) carries the Stopped tag after its state tag and, when its source gave a reason, gives it in a Lede in the same place.
- **Activity:** the area's name as h1, a lede, then one section, Events: its head with the controls (the checkbox for hidden cases, the case select) at the right, a line on the record's chain under the heading, the short table of the record's events across cases with its columns fixed, and the ghost button for older events 16 px below.
- **Statistics:** the area's name as h1, a lede, then two full-width sections: By pack, a data table with the checkbox for hidden cases at the right of its head and a total row when there is more than one pack; and Tokens by role, a data table.
- **Instance:** the area's name as h1, a lede, then two sections: Project, a facts table at most 72ch wide; and Packs, a data table of disclosure rows under one explanatory line, each row opening to an inner table of the pack's cases and the lines under it.
- **Section head:** the heading at the left and a group of controls at the right, both on the bottom edge, 16 px apart at the least; the controls stand 16 px from one another. An explanatory line may stand 4 px under the heading.
- **Sticky order:** banners stick to the top; the line tabs stick below them; anything scrolled to by address stops 56 px below the banners.

## Elevation & Depth

Flat. No surface casts a shadow. Depth is tonal: ground, layer, accent, in that order, with 1 px rules between rows. Inset box-shadows are used only to draw lines (the tab underline, the current area's 3 px line in the header bar, the rule around the wait tag).

### Named Rules
**The Three Tones Rule.** A surface is ground, layer or accent. Something nested in a layer (a code block, an inner table) returns to ground instead of adding a fourth tone or a border.

## Shapes

Square. Cards, panels, notices, tables, buttons, the select, strip cells, bar segments and swatches all have right-angled corners. Two forms are round by nature in Carbon and stay so: the tag (24 px high, 12 px radius) and the 8 px status dot.

Borders are rare and each means something: a 1 px rule under a table row, a full 1 px border around a notice, a 1 px outline around the chosen row, a 1 px underline on the select, a 1 px frame on switcher buttons. Icons are 16 px, drawn in a single 1.5 px stroke with round caps and joins, coloured by the text they stand beside.

## Components

### Header bar
A 48 px bar in `shell` with the product name in semibold `shell-current`, the areas as links and the instance's status at the right in mono with an 8 px dot (green, red or gray) before its words.
- **Link:** `shell-text`, 16 px side padding, full height.
- **Hover:** `shell-hover` ground, `shell-current` text.
- **Current:** `shell-current` text and a 3 px inset line in `shell-line` at the bottom edge.
- **Focus:** the 2 px outline in `shell-current`.

### Cards
A running case. White layer, 16 px padding, no border, no shadow, square.
- **Order:** name with Running tag and the run id at the far right; a metadata line; the wait notice when a decision is ready; four figures; the lead attempts strip pinned to the bottom.
- **The whole card opens the case:** the name is the link and covers the card. On hover the card takes `layer-hover` and the name is underlined; on keyboard focus the card takes the 2 px outline and the name shows none of its own.
- **Loading:** two 232 px blocks in `skeleton`.

### Panels
A white layer with 16 px padding holding one thing: the claim with its candidate, or the chain that backs it. Not a link, no hover.

### Figures
A value in Figure type over a Label. A missing value is a dash. Where the figure leads to the section that backs it, the whole figure is a link, the label is blue and underlines on hover, and focus is offset 4 px outside.

### Data table
The page's main surface.
- **Header:** 48 px, `layer-accent`, Body strong, 16 px side padding. Numeric columns are right-aligned.
- **Sortable header:** the whole cell is a button with the label and an arrow icon (both arrows in text-secondary when unsorted, one arrow in the sort's direction otherwise); hover takes `layer-accent-hover`; the cell carries `aria-sort`.
- **Rows:** white, 48 px for one line, cells top-aligned, a `border-subtle` rule below. Cell text is Body in primary text. Numeric cells are Mono figure. A second line in a cell is a Label in text-secondary.
- **Record links:** a cell that names records (a decision's id, the usage records an agent's cost sums) holds each id as a Mono link to the event that recorded it, on one line.
- **Row that opens:** pointer cursor, `layer-hover` on hover; its link (Body strong, primary text, underlined on hover) or its button is the keyboard's way in, and the row shows its link's focus as a 2 px outline in the link's place.
- **Row states:** chosen (`layer-selected` with a 1 px `border-selected` outline), ready for a decision (`wait-fill`, with the wait tag in the row), named by the address (`highlight`), dead end (`background`). On any tinted row links take `link-hover`.
- **Group header:** a 40 px white row with the group's name and its counts as a Label; later groups are set off by 8 px of ground.
- **Total row:** the last row of the Statistics table by pack, shown only with more than one pack. It is set off from the rows it sums by 8 px of ground above it, as a later group is; its first cell names it ("All packs") in semibold primary text, not a link, and its figures stay Mono figure. The row does not open.
- **Tag in a cell:** a tag that follows the row's link or an id stands 8 px to its right on the same line, with -2 px above and below, so the 24 px tag keeps to the cell's 20 px line and the row keeps its height.
- **Caption:** every table has one, visually hidden.
- **Result of a run that takes units:** the first column is Unit, followed by State (the unit's tag, with why it was handed back, withdrawn or lapsed as a second line, at least 160 px wide), and the attempts' state is headed Attempt state; a Publication column before Evidence holds the reference over the publication's time. The reference is a Mono link that opens a new tab only when it shows where it goes (an https address without user name or password, written as the browser writes it); its text is the whole address up to 28 characters, else its origin whole and at least the last 10 characters of the rest after an ellipsis, where the line may break; its title is the whole reference and its accessible name the whole reference with "(opens in a new tab)". Any other reference is Mono text, shortened in the middle to 28 characters with the whole in its title. The ratio a running card, a completed row, a case's head and Statistics give for such a run is the units verified of the units taken, labelled "units verified".

### Short table
The record's events in Carbon's short row: 32 px header and rows (cells pad 6 px above and 5 px below), a 32 px toggle column. It is the table of a case's Record section and of Activity.
- **Across cases (Activity):** a seventh column names each event's cases, and the columns are fixed (`table-layout: fixed`), so they stand where they stood whatever the rows hold: toggle 32 px, Seq 80 px, Time 168 px, Actor and Operation 22% each, Record 184 px, Case the width left. Seq, time and record keep to one line; actor and operation wrap anywhere; the case cell wraps between ids.
- **Facts table (Instance):** two columns, What and Value, at most 72ch wide, in the short row's measures: a 32 px header and 32 px rows. Each row is headed by a row header (`th scope="row"`) in Body on the layer, with the same rule below as the value beside it. A value is Body; a size or a count in it is Mono figure, a seq or a port Mono; a second paragraph in a value is Body in text-secondary.
- **Inner table:** a table opened under a row (an attempt's timeline, a pack's cases) is on ground. Its header is 32 px, in Label's size and tracking at semibold, on ground with a `border-subtle` rule below; its rows are 36 px (cells pad 7 px above and 8 px below) with no rule under the last. A lone tag in a cell takes -2 px above and below, so the row keeps its height.

### Tags
A pill 24 px high with 8 px side padding and Label type, in one of seven tones (ok, work, bad, wait, idle, dead, known). The wait tag carries a warning icon and an inset 1 px rule in `wait-line`. A tag always holds a word, and may hold a count with it.
- **Units:** a unit a run took from its pack's source shows its state as a tag in the tone of the attempt state it stands nearest: Working (held) in work, Published in ok, Handed back and Lapsed in dead (as closed and expired), Withdrawn in idle (the source's own doing). The tones repeat attempt states'; the word tells them apart. A run whose source said to stop carries Stopped in idle.
- **Hidden:** the mark of a hidden case, the word "Hidden" in the idle tone. It stands directly after the case it marks: after the pack's name in a completed row, after the case's id in the Case column of Activity and in a pack's cases on Instance, and after the state tag in a case's head.

### Attempts strip
The signature. One square-cornered cell per attempt in record order, coloured by state, with a legend below: an 8 px swatch, the count and the state's word for each state present.
- **Standard:** 12 px high, cells up to 12 px wide, 2 px gaps. In completed rows.
- **Lead:** 20 px high, cells up to 24 px wide. On a running card and in a case's head.
- **Dense:** above 64 attempts the gaps close.
- **Empty:** the Label "No attempts yet".
- The cells are hidden from assistive technology; the legend is the strip's text.

### Line tabs
A sticky row of links to the case's sections on ground, with a 2 px `border-subtle` line beneath.
- **Tab:** 40 px, 16 px side padding, text-secondary; a count in 12 px mono may follow the name.
- **Hover:** primary text, 2 px line in `border-strong`.
- **Current:** primary text, semibold, 2 px line in `link`; marked `aria-current`.

### Notices
A full 1 px border, a tinted fill, a 16 px icon and a semibold title over body text; 12 px by 16 px padding.
- **Wait:** `wait-fill`, `wait-line` border, warning icon in `wait-ink`. "Ready for your decision" on a card.
- **Error:** `error-fill`, `error-line` border and icon.
- **Banners:** the same notices in a sticky live region at the top of the page, on ground.

### Disclosure rows
A row with a 48 px square toggle in its first column (32 px in the short table) holding a chevron that turns 90 degrees when open. The row's detail is the next row, indented to the toggle's width, holding an inner table or a code block. Under an inner table a line may say what its figures hold (the `.held` line): Body in text-secondary, 8 px below what precedes it, at most 96ch, with the record's own names in Mono, each kept on one line. Clicking the row anywhere but a link or button toggles it; the toggle carries `aria-expanded` and an `aria-label`.

### Stacked cost bars
An 8 px bar on a `layer-accent` track, one square segment per kind of token, the widest role filling the width. The same colours appear as 8 px swatches in the headers of the columns that give the numbers. The table by agent gives the same kinds as numbers without bars, and ends in a column of record links to the usage it sums.

### Select
32 px high, at least 192 px wide, white, no border but a 1 px `border-strong` underline, a chevron at the right, its Label to the left in text-secondary. Hover takes `layer-hover`.

### Checkbox
"Show hidden cases": a native 16 px box in primary text (`accent-color`) with its label in Body to the right, 8 px apart, in a row 32 px high with 8 px side padding, as high as the select. Box and label both take the pointer cursor. The pair shows its focus as one, the 2 px outline around both, and the box none of its own. It is shown only where the project has a hidden case; the browser keeps its setting.

### Section-head controls
The controls of a section stand in one group at the right of its head, 16 px apart, centred on one line: the checkbox first, then a select with its label. A head with one control keeps the group.

### Buttons
- **Ghost:** 32 px, 16 px side padding, link-blue text on nothing; hover takes `layer-hover` and `link-hover`. When it names what is already shown it is primary text in semibold with `aria-current`. While it works it says so, stays focusable and takes text-secondary.
- **Switcher:** adjoining 32 px buttons with a 1 px primary-text frame; the pressed one is primary text as ground with white text (`aria-pressed`), and shows focus as a 3 px white inset ring inside the outline.

### Code block
Ground fill, 16 px padding, Mono block, at most 480 px high, scrolling in itself, focusable and labelled.

### Empty states
An empty section says so in one Body sentence in text-secondary. An area with nothing to show says so in its Lede under the h1. An empty project is a white block (32 px padding, max 72ch) with a Headline and one sentence naming the next step.

## Do's and Don'ts

### Do:
- **Do** build new surfaces from the three tones: `background`, `layer`, `layer-accent`.
- **Do** give every state its word: a tag, a legend entry, or words beside the icon.
- **Do** set ids, hashes, seq numbers and table figures in IBM Plex Mono with tabular numerals, right-aligning numeric columns.
- **Do** show focus as a 2 px `focus` outline, inset by 2 px (`shell-current` on the header bar); where a whole card or row is the target, draw it on the card or row and not on the link inside.
- **Do** make the whole card or row the target of its one action, with a real link or button inside it for the keyboard and screen readers.
- **Do** switch links to `link-hover` on any tinted row, so they keep 4.5:1.
- **Do** keep every solid mark (strip cell, legend swatch, bar segment) at 3:1 or more on each ground it can stand on, hover included.
- **Do** keep row heights to 48 px, 32 px in the short table and 36 px in an inner table, and all spacing to the scale.
- **Do** keep motion to the 110 ms `cubic-bezier(0.2, 0, 0.38, 0.9)` state transition, and remove it under `prefers-reduced-motion`.
- **Do** give every table a caption, every icon-only control a label, and every sortable header its `aria-sort`.
- **Do** style with classes only; the content security policy allows no inline style or script and no network resource.

### Don't:
- **Don't** show a state by colour alone.
- **Don't** add drop shadows, gradients or rounded corners to surfaces; only the tag and the status dot are round.
- **Don't** mark a notice with a bar down one side; it carries a full border, an icon and its title.
- **Don't** set text in capitals or widen tracking beyond the scale's 0.16 px and 0.32 px.
- **Don't** use a state fill without its ink, or a strip colour as text.
- **Don't** use the link blues for anything but links, selection, focus and the "in work" state.
- **Don't** introduce a typeface, a fourth weight of Plex Sans, or a size outside the ramp.
- **Don't** disable a control that holds the focus; mark it `aria-disabled` and say what it is doing.
- **Don't** add a dark theme or a small-screen layout by overriding tokens piecemeal; neither exists in this system.
