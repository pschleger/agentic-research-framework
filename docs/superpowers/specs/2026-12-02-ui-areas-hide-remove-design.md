# Activity, Statistics and Instance; hiding a case; removing a pack: design

Status: hiding a case and the Activity, Statistics and Instance pages are built; removing a pack (section 9) is designed, not built.

This document designs the three areas of the case UI that follow the overview and the case page, and the two actions that keep a project tidy. The case UI is designed in [`2026-12-02-case-ui-design.md`](2026-12-02-case-ui-design.md) and described for its user in [`docs/USING.md`](../../USING.md); the record and its stores are described in [`docs/ledger-cyoda.md`](../../ledger-cyoda.md).

Terms: a **pack** is a unit of work, the directory `packs/<name>/` in the project with its problem definition. A **case** is one run of a pack (a `Run` record). The **owner** is the person running the research. The copies of a pack under `.arf/packs/` are the ledger service's own and are not something the owner handles.

## 1. Intent

A project gathers packs and cases over time. In a project such as one working on units from pequalnp.com, a unit is fetched as a pack, run, and its result published elsewhere; after that its local record is no longer needed. Spikes and runs that went wrong sit beside the ones that count.

The owner wants three more views and two actions:

- **Activity**: what has been going on in the project, across cases.
- **Statistics**: what the packs achieved and what that cost.
- **Instance**: what the project holds, pack by pack, so that the owner can see what could be cleared out.
- **Hide a case**: take a spike or a failed run out of the views and the numbers. Nothing is deleted.
- **Remove a pack**: delete a finished unit of work entirely.

## 2. Goals, non-goals, anti-goals

**Goals**

1. Three read-only pages in the case UI, plain and built from the parts the UI already has.
2. Hiding a case leaves a trail and leaves the record's hash chain as it is.
3. Removing a pack deletes everything of it, on disk and in Cyoda, and leaves a record that verifies, with one event saying what was removed.
4. Both actions are asked for in a session and carried out by the ledger service.

**Non-goals**

- Any action in the UI. The UI stays read-only.
- Charts, trends over time, money figures.
- Removing a single case. A case is hidden; a pack is removed.
- Restoring a removed pack.
- Each record's audit history from Cyoda, the instance's log, and a "since you last looked" mark in Activity.

**Anti-goals**

- Agents calling Cyoda's API. The client secret stays in the ledger service, and the service is where the rules are enforced.
- A second definition of any figure. Statistics uses `arf/figures.py`.
- Deleting anything outside the project directory, or anything the owner was not shown first.
- A record that fails verification after an action completed, or one that cannot be completed after an interrupted removal.

## 3. Order of the work

Three pieces, each planned and built on its own, in this order:

1. Hiding a case (section 4). The pages need to know what is hidden.
2. The three pages (sections 5 to 8).
3. Removing a pack (section 9).

## 4. Hiding a case

**What it is.** A hidden case has `hidden: true` on its `Run` record. It is recorded with the log's existing `update` operation on the run, together with a `Decision` record as every owner action has. No event is changed or removed, so the chain is untouched. Showing the case again sets `hidden: false` the same way. *(Author's call: a field on the run, not a new run state. The UI and the service both branch on the two states `open` and `ended`, and a hidden case is still an ended one.)*

**Tool.** `set_hidden(run_id, hidden, decision)`, an owner tool like `end_run`: it needs the owner's decision and records it with action `hide run` or `show run`. It applies to ended runs only; for an open run it refuses and says to end the run first. It is the one change the service allows on an ended run.

**Skill.** `/arf:hide-case <run id>` and `/arf:hide-case <run id> --show`. The coordinator shows the case's pack, tier, state, end time and outcome, asks the owner to confirm, and calls the tool.

**Effect.**

- `/arf:status`, `/arf:report`, the export and `arf-replay` are unchanged: a hidden case is still in the record and can be reported and replayed.
- In the UI, the overview, Activity and Statistics leave hidden cases out. One switch, "Show hidden cases", on each of those pages brings them back, marked "Hidden". The browser remembers the switch; nothing is written to the record. A hidden case's page still opens by its address and says that the case is hidden.
- The Instance page always lists hidden cases, marked, since it shows what the project holds.

## 5. What the three pages share

- They replace the three placeholder sentences behind the header bar's Activity, Statistics and Instance.
- They read the same in-memory record the overview reads, through new `GET` routes under `/api`, and follow it with the page's existing poll.
- They are built with the stylesheet and the modules the UI has (`dom.js` tables, tags, formatters; the Record table of `case-record.js`), under [`DESIGN.md`](../../../DESIGN.md). The page work is done under the Impeccable skill as an extension of the established surface, as the plan for the case UI describes.
- No pack-specific wording. No network resources. Text a participant wrote reaches the page as text.

## 6. Activity

The Record table of a case page, for the whole project.

- One table, newest first: `seq`, time, actor, operation, the record it changed, and the case or cases the event belongs to. An event on a record that several cases share (a scoring target, its checker drafts and its checker) names each of them; an event that belongs to no case shows a dash.
- A row opens to the event's full JSON. "Older events" loads the next page.
- One filter: by case. The line above the table states the `seq` the chain is verified to, as on a case page.
- A record ID links to where the case page shows it; a case ID links to the case.
- Events of hidden cases are left out unless the switch is on. An event that belongs to both a hidden case and a shown one is shown.

Server: `/api/events` gives each event the run IDs it belongs to (`case.run_ids`) and takes a parameter to leave out events all of whose runs are hidden.

## 7. Statistics

Two tables.

**By pack**, one row per pack and a total row:

- cases, and how many of them are running
- instances with a verified result, of the instances in the tiers its cases ran, each instance counted once across the pack's cases. Per case this is the coverage the overview shows (`figures.coverage`); for the pack, the instances of its cases are joined and so are the ones with a verified result
- results the owner accepted
- dead ends: attempts refuted, closed or expired
- defects filed
- tokens, and agent time
- first and last activity

A pack's row links to the overview filtered to that pack. Scores are not summed or compared across packs, since each pack defines its own.

**Tokens by role**, for the project: one row per role, split into input, cache read, cache creation and output, with agent time, as the Cost section of a case shows it.

Hidden cases are left out of both tables unless the switch is on. A pack all of whose cases are hidden has no row then.

Server: `/api/statistics`, computed from the record with `figures.best`, `figures.coverage` and `figures.usage` per run. Joining the instances of a pack's cases is a function in `arf/figures.py` beside them.

## 8. Instance

What the project holds. Read-only; it is what the owner reads before hiding a case or removing a pack.

**The project**, a short list of facts: the store; for Cyoda the instance's status and ports; the `seq` the chain is verified to and the number of events; the size on disk of the record (`.arf/cyoda` or `.arf/ledger`), of the artifact store and of the service's pack copies. For Cyoda the line says that the database keeps the history of removed packs, so its size does not fall after a removal.

**Packs**, one row per pack, opening to its cases:

- the pack's name, whether `packs/<name>/` is present and its size on disk
- cases: how many, running, hidden
- last activity
- what it holds in the record: events, and records by kind
- artifacts: how many and their size on disk. An artifact that several packs name is counted for each of them, and the line says so when it happens
- the size of `runs/<run id>/` over its cases

Each case under a pack shows its ID, tier, state, the "Hidden" mark, when it ended, its events and the size of `runs/<run id>/`.

A pack is "everything `remove_pack` would take" (section 9); the page and the tool use one function for that, so the page shows what a removal would delete.

*(Author's call: counts by kind come from the record, not from listing Cyoda's entities. The two agree in a sound store, and the page stays the same for both stores. The size of the database on disk is the one Cyoda-specific figure.)*

Server: `/api/instance`. Sizes on disk are read when the page asks and are not part of the poll's refresh more often than once in ten seconds.

## 9. Removing a pack

**What belongs to a pack.** Decided from the record, by one function the Instance page also uses:

- every `Run` whose `pack` is the name, and every `Target` whose `pack` is the name (the scoring targets of every version, and branch targets)
- every record that hangs from those: attempts of the runs; artifacts, check runs, reviews and defects of those attempts; checker drafts and checkers of the targets; decisions, messages and usage of the runs; and decisions that belong to no run and whose subject is one of these records
- every event on any of those records

On disk:

- `packs/<name>/`, the pack's own directory
- `.arf/packs/<name>/`, the service's copies
- `runs/<run id>/` of each of its runs, with reports and exports
- every artifact file that no remaining record names
- **working directories the record does not know.** The coordinator places checker authors' and probes' directories by convention (`checkers/<target id>/`, `probes/<target id>/`); nothing records them. The service lists as candidates the directories named exactly after one of the pack's target or run IDs, one or two levels below the project root (`<id>/` or `<anything>/<id>/`), outside `runs/` and `.arf/`. The candidate is the ID-named directory itself, never its parent. Each is deleted only if the owner confirms it by its path.

**Tools.**

- `removal_plan(pack)`, readable by the coordinator: what a removal would delete (cases with state and end time, counts of events and of records by kind, the paths with their sizes, the candidate working directories), and what stands in its way.
- `remove_pack(pack, also, decision)`, an owner tool: `also` is the list of candidate working directories the owner confirmed. The decision is recorded in the removal event, since the `Decision` record of a removed pack would itself be removed.

**Conditions.** The tool refuses, with the reason, when:

- a run of the pack is open. It is ended first.
- a path to delete resolves outside the project directory, or is a symbolic link.
- an earlier removal was interrupted and not yet completed (below).

Runs of other packs may be open. The removal happens under the service's lock, between two ledger calls; record IDs do not change, so agents at work on another pack are not affected.

**The record after a removal.**

- The pack's events are taken out of the log. The remaining events keep their content and their recorded times, are numbered again from 1 without gaps, and each one's `prev` is computed again. The result verifies like any log.
- Record IDs are not reused. The log keeps one counter for all IDs; the removal event carries the counter's value, and replay never lets the counter fall below it.
- One event is appended: a new operation, `remove_pack`, with the pack's name, the IDs of the removed runs and targets, the number of events and of records by kind removed, the owner's decision (question and answer), the ID counter, and for each transcript the IDs of the messages whose usage the removed runs had counted. Replay accepts it and changes no record; it keeps those message IDs as counted, so that a session which worked on the removed pack and goes on to another run does not have its earlier messages counted again for that run. It is the only trace of the pack. *(Author's call: usage is kept from being counted twice only through the message IDs that `Usage` records name, and those records go with the pack.)*
- `seq` numbers and hashes of every event after the first removed one change. Exports and reports written before the removal are self-contained and still replay on their own; they no longer match the project's log. An export of another pack's run that was written earlier holds the project's whole log of that time, the removed pack's events included, and is left as it is. The skill says both before the owner confirms.

**Carrying it out.** A removal must end in one of two states: not done, or done. The builder designs the steps so that an interruption at any point is completed or undone when the project's record is next opened, in either store:

- The new log is prepared in full and written to a journal under `.arf/` before anything is changed.
- File store: the log file is replaced by rename.
- Cyoda: `Event` entities from the first removed `seq` on are replaced by the new ones, and the entities of the removed records are deleted. The `Event` model has `seq` as a unique key, and the client has no delete call today; the builder adds what the client needs (`DELETE /api/entity/{id}`, `cyoda help crud`). cyoda-go 0.9.1 deletes logically: a deleted entity leaves the current state, and its change history stays in the instance's database and can be read as of an earlier time. That is accepted: the removal is complete when the pack is gone from the current state, and the database does not shrink. Physical deletion follows when cyoda-go supports it. The UI's rule of sending no write is unchanged: this is the ledger service.
- Files and directories are deleted after the record is in its new state. A file that fails to delete is reported with its path; the removal is still done.
- Opening a project whose journal shows an unfinished removal completes it before anything else.

**Skill.** `/arf:remove-pack <name>`. The coordinator calls `removal_plan`, shows it to the owner in full, names each candidate working directory and asks which of them to include, states that the removal cannot be taken back and that earlier exports will no longer match the record, asks the owner to confirm with the pack's name, and calls `remove_pack`.

**The UI during and after a removal.** The UI reads a record that so far only grows. After a removal the log is shorter or differs from what the UI holds. The UI's reader checks that the first new event continues the chain it holds (`prev` equals the hash of its last event) and that `last_seq` has not gone down; otherwise it reads the record again from the start. The page already draws anew when `last_seq` goes down. While a removal on Cyoda is under way the UI may read a log with a gap; it shows that as it shows any damaged record, and reads again on the next poll.

## 10. Decisions and calls

Decided by the owner:

- The UI stays read-only; both actions are skills in a session.
- A case is hidden, not removed; hiding leaves a trail and the chain intact.
- A pack is removed entirely, including its own directory.
- Activity is the Record table across cases with a filter by case, and nothing more for now.
- Statistics is by pack, with tokens by role.
- Instance shows the relevant information on packs and cases; it is the least important of the three.
- In Cyoda a removal deletes logically; the history cyoda-go keeps of deleted entities is ignored, and physical deletion comes with a later cyoda-go.

The author's calls, open to change:

- Hiding is a field on the run, recorded with the existing `update` operation and a `Decision`.
- Hiding and removing apply to ended cases only.
- Both actions go through ledger tools; agents do not call Cyoda.
- Removing a pack rewrites the log (new `seq` and `prev` from the first removed event on), appends one `remove_pack` event and keeps record IDs from being reused.
- Runs of other packs may be open during a removal.
- Working directories the record does not know are offered as candidates and deleted only when confirmed by name.
- An artifact file is deleted only when no remaining record names it.
- The removal event keeps the message IDs whose usage the removed runs counted.
- Earlier exports of other packs' runs are left alone, though they hold the removed pack's events.
- A pack's coverage in Statistics joins the instances of its cases' tiers.
- The Instance page's counts come from the record; it lists no Cyoda entities and shows no instance log.
- One switch, remembered by the browser, shows hidden cases.

## 11. Testing

- Hiding: the tool on an ended and on an open run; the record replays with the field; a hidden case is absent from the overview's, Activity's and Statistics' answers and present with the switch; export and replay of a project with a hidden case.
- The pages' server functions against ledgers built in the suite: events shared by several cases, a pack with only hidden cases, a project with two packs, a missing pack copy.
- Removal, in both stores: a project with two packs whose events interleave; the remaining log verifies and replays to the state of the other pack's records unchanged; record IDs issued afterwards are higher than any removed one; artifacts shared with the remaining pack are kept; nothing outside the project is touched; the refusals of section 9.
- Interrupted removal: stopped after the journal is written, after the record is changed, and midway through the Cyoda replacement; the next opening completes it.
- The UI reads a record that was rewritten under it and shows the new state.
- The pages are checked in a browser at 1280 px and 1600 px.

## 12. Left to the builder

- JSON shapes of the new routes and the layout of the modules.
- The journal's form and the order of the Cyoda calls, within section 9's rule.
- How the Record table of a case is shared with Activity.
- The wording of the skills and of the tools' refusals, in the plugin's plain style.
- The documentation: `docs/USING.md` (the three pages, hiding a case, removing a pack and what it does to earlier exports) and `docs/ledger-cyoda.md` (the service deletes entities when a pack is removed).
