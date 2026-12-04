---
version: 1
slug: "server-arf-ui-static-index-html"
primary_target: "server/arf/ui/static/index.html"
related_targets: ["server/arf/ui/static/carbon.css","server/arf/ui/static/app.js","server/arf/ui/static/dom.js","server/arf/ui/static/overview.js","server/arf/ui/static/case.js","server/arf/ui/static/events-table.js","server/arf/ui/static/activity.js","server/arf/ui/static/statistics.js","server/arf/ui/static/instance.js","server/arf/ui/static/hidden.js"]
---

# Case UI: cases, activity, statistics and instance

Scope: the five pages `arf-ui` serves from `server/arf/ui/static/`, under the four areas of the header bar: the overview of a project's cases (`/`) and the page of one case (`/case/<id>`), both under Cases; Activity (`/activity`), the record's events across cases; Statistics (`/statistics`), what each pack achieved and cost; Instance (`/instance`), what the project holds. Visitor mode: Operate. Build path: code-led.

Audience and job: the run's owner, at their own machine, beside a Claude Code session or days later without one. On the overview: does anything need me, and what did the finished cases achieve? In a case: what is the result, can it be trusted, how was it reached? On Activity: what was recorded last, and by whom, in which case? On Statistics: what did each pack achieve, and at what cost? On Instance: where is the record kept, is its chain verified, and what would go with a pack if it were removed?

Content: only what the record holds, under the pack's own names. Read-only; no action on the page beyond navigation, filter, sort, group, open and showing hidden cases. A hidden case is left out of the overview, Activity and Statistics unless "Show hidden cases" is checked, and is marked with a Hidden tag wherever it is shown; Instance always lists it. The browser keeps the checkbox's setting; nothing is written to the record.

Constraints: no network resources, no build step, CSP `default-src 'self'` (no inline style or script), WCAG 2.1 AA, widths 1280 and 1600 px, no dark theme, no small-screen layout in this piece.

Confirmed by the owner: a polished result would feel wrong if it were too sparse to scan, or if decoration came before content.

Memorable moment: a case read at a glance from its attempts strip, before any number is read.

## Where the build departs from the mockup

- The pack filter is a select and the order is set by sortable column headers: Carbon's data table, and real controls for keyboard use.
- "Ready for your decision" and banners carry a full border, an icon and their word, not a bar down one side.
- Decisions and Cost are stacked full width: the cost table has up to eight columns.
- The attempts strip is one cell per attempt in record order.

## Direction contract

THESIS: The record, laid out to be scanned. One page answers a case in the order of the owner's questions, and every figure leads to the row that backs it. It refuses the dashboard of metric tiles and charts that summarise without showing the evidence.

OWN-WORLD: IBM Carbon, Gray 10. Ground #f4f4f4, layers #ffffff, a Gray 100 (#161616) header bar, Blue 60 (#0f62fe) for links, selection and focus. Square corners, 1 px Gray 20 rules, the 8 px spacing scale, 2 px inset focus. IBM Plex Sans for everything read; IBM Plex Mono for ids, hashes, seq numbers and figures in tables, tabular numerals. Carbon data tables, tags, line tabs. States as Carbon tag colours, each with its word: green accepted and verified, blue in review, gray open, red refuted, darker gray closed and expired, yellow for ready for the owner's decision. A unit taken from a pack's source takes the tone of the attempt state it stands nearest: Working blue, Published green, Handed back and Lapsed darker gray, Withdrawn gray.

STORY: The owner sees which cases run, which wait for them and what the finished ones achieved; opens one; reads the result, checks what backs it, follows how it was reached, and goes back to the session to decide.

FIRST VIEWPORT: Overview at 1280: black header bar (product name, Cases, Activity, Statistics, Instance; instance status and last seq at the right). Below, the project's name and path, then Running as cards two across, each with pack and run id, the ready mark when it applies, score, coverage, tokens, agents at work and the attempts strip with its legend; then the head of the Completed table with its pack filter. Opening a case is the primary action: the whole card and the whole row.

FORM: Signature move: the attempts strip, one cell per attempt in record order, coloured by state, with a worded legend of counts; the same strip on a running card, a completed row and the case header. seed: none (pinned) — "yeah, let's use Carbon as the direction"; layout fixed by the mockup the owner approved ("That's about right", "I'm fine with things now"), `docs/superpowers/specs/2026-12-02-case-ui-mockup.html`. Motion: none beyond 110 ms state feedback on hover and focus, and new rows of a running case appearing in place.

FINISH: unreviewed and undocumented is unfinished; this build ends with the finish review, the verdict, DESIGN.md, and every shipping raster carrying its provenance
