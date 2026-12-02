# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Users

The run's owner: the person who starts and steers research runs with this framework, at their own machine. They look at the case UI in two situations: while a run is going, to see where it stands and whether something waits for their decision; and days later, with no session running, to go back through a completed case.

## Product Purpose

The agentic research framework is a Claude Code plugin that runs agentic research under a ledger: every attempt, check, review, defect and decision of a run is recorded in a hash-chained event log in the project's own store.

The case UI is the browser view of that record. Started with `arf-ui` in a project, it lists the project's cases (a case is a run), running ones first, and opens one case on a page with six sections: Result, Evidence, Path, Decisions, Cost, Record. Success is that the owner can tell, from the record alone, what a case found, what backs it, how it got there, what they decided, and what it cost.

## Positioning

Every figure on the page is computed from the recorded events by the same code the framework itself uses, and every claim leads to its evidence: the check that verified it, the artifact by its hash, the event by its sequence number.

## Operating Context

- Runs on the owner's machine against the project's local store: a local Cyoda instance under `.arf/cyoda/`, or the file store under `.arf/ledger/`.
- The owner's main working place is the Claude Code session; the UI sits beside it in a browser window, or is opened alone later.
- A running case changes while it is watched; the page follows the record by polling.
- Research packs define the problem space. A pack names its own score (`[score].per_instance`), its direction (`better`) and its aggregate; the UI shows them under the pack's names.

## Capabilities and Constraints

- Read-only. Decisions are made in the session, not in the UI.
- Pack-neutral: no vocabulary from any one pack is built into the page.
- "Ready for your decision" is a hint inferred from the state of the record, shown on open cases only.
- Loopback only; no network resources: fonts, scripts and styles are served from the tool itself.
- No build step and no Node: plain HTML, CSS and JavaScript modules, under a `default-src 'self'` content security policy (no inline styles or scripts).
- Terms: case (a run), target, attempt, check, review, defect, decision, artifact, record (the event log), pack, tier.

## Brand Commitments

The look follows IBM Carbon: its design tokens, the Gray 10 theme, IBM Plex Sans and IBM Plex Mono.

## Evidence on Hand

- A demo project with three cases (ended, in review, open) built by `server/tests/ui/make_demo.py`.
- Real runs of the packs in this repository, where a project holds them.
- No screenshots, logo or marketing material exist; none are to be invented.

## Product Principles

1. The record is the authority; the page adds nothing the record does not hold.
2. Every figure leads to what backs it.
3. The same page serves a running and a completed case.
4. The pack's words, not the tool's.
5. Dense enough to scan; content before decoration.

## Accessibility & Inclusion

WCAG 2.1 AA.
