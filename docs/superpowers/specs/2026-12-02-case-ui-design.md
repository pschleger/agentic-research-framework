# Case UI: design

Status: built.

This document designs a browser UI for the record a project keeps in its local Cyoda instance. The record, its entities and the instance are described in [`docs/ledger-cyoda.md`](../../ledger-cyoda.md); the plugin that writes it is described in [`2026-11-28-plugin-core-design.md`](2026-11-28-plugin-core-design.md).

Terms: a **case** is a run (`Run` record). The **owner** is the person running the research. Everything else uses the ledger's terms.

## 1. Intent

Someone running research with the framework wants to see all cases of a project, running and completed, and open one to go through it. On the overview they ask: does anything need me, and what did the finished cases achieve? Inside a case they ask: what is the result, can it be trusted, and how was it reached?

The session answers these in text today (`/arf:status`, `REPORT.md`). The UI answers them at a glance, updates while a run is under way, and works when no session is running, so that a case can be gone through days later.

## 2. Goals, non-goals, anti-goals

**Goals**

1. An overview of the project's cases: running ones first, the ones ready for an owner decision marked, completed ones below.
2. One case page, the same for a running and a completed case, that reads in the order of the owner's questions: result, evidence, path, decisions, cost, record.
3. A running case updates on the page without a reload.
4. The UI works on its own: one command in the project, with or without a session running.
5. No pack-specific logic or wording. Instance parameters and score fields are shown as the pack declares them.

**Non-goals for this piece**

- Writing to the ledger. The UI is read-only; owner decisions are answered in the session.
- The Activity, Statistics and Instance areas (section 9). They have a place in the navigation and are designed and built after this piece.
- Showing what an agent is doing between two ledger steps. The UI shows recorded steps only.
- A dark theme, small-screen layouts, more than one project in one UI.
- Changing how the instance authenticates. It stays in JWT mode.

**Anti-goals**

- Asking anything of agents. Agents are not told about the UI and send it nothing; it learns of changes by reading the ledger's events.
- A second definition of any figure. Scores, best results and coverage come from the same code the ledger service uses (section 5).
- Blocking or slowing a session. The UI never takes the project's ledger lock.
- New runtime dependencies for the plugin, or a build step. The plugin installs with `uv` alone.

## 3. How it runs

`arf-ui`, a console script of the `arf` package, is run in a project directory (or with `--project <dir>`). It starts a local HTTP server on a free port of 127.0.0.1, prints the URL and opens the browser. `--no-open` leaves the browser alone and `--port` names the port. It runs until interrupted.

The server is the Python standard library's HTTP server inside the `arf` package. It does four things:

1. Makes sure the project's Cyoda instance is running (section 4).
2. Reads the record from Cyoda and keeps the state it leads to in memory (section 5).
3. Answers read-only JSON requests from the page (section 6).
4. Serves the page's static files, which ship inside the package.

A project whose record is kept in the file store has no Cyoda instance. `arf-ui` reads its event log file instead and everything else is the same. *(Author's call: this costs one small reader and avoids refusing a project for its store.)*

A project with no record gets a page that says so and names `/arf:run`.

## 4. The instance

The UI uses the project's instance on its kept ports (`.arf/cyoda/ports.json`) and the ledger service's stored M2M client (`.arf/cyoda/client.json`). cyoda-go has no read-only role, so a second client would add nothing; the UI's code sends only reads. The secret and tokens stay in the server process and never reach the browser.

- **A session is running.** `CyodaInstance.start()` already recognises the recorded process on the instance's ports and uses it as it is. The UI attaches to it.
- **No session is running.** The UI starts the instance. On exit it stops the instance if it is still the process the UI started and no session serves the project. A session that serves the project holds a shared lock on `.arf/live` (`server/arf/inbox.py`), which the UI tests without waiting; it never touches the ledger lock.
- **The instance goes away while the UI is open** (a session ends and stops it). The next read fails; the UI starts the instance and reads again. The page shows that it is reconnecting and keeps what it has.
- **A session starts while the UI's instance runs.** The session adopts the running instance and stops it when it ends; the case above then applies. If the UI exits first, it leaves the instance to the session.
- **A session is open but has made no ledger call.** It holds the lock on `.arf/live` and has not adopted the instance. If the UI exits then, it leaves the instance running and the session does not stop it; the next start of the project's instance, by a session or the UI, adopts it and stops it on its own exit. *(Known limit.)*
- **Known limits of the shared instance.** An instance left by a UI that was killed is adopted by a later UI but stopped only when a session closes the project. With an instance running and no usable process record, a session picks fresh ports and starts beside it; the start lock does not cover that. A recorded process on ports other than the kept ones makes the UI report the instance unavailable until a session opens the project. A starter waits for another for up to 90 s.

The UI does not provision: it imports no models and creates no client. If `.arf/cyoda` lacks its client secret or `cyoda` is not on `PATH`, the page says what is missing.

Two cyoda processes never run on one project's data: they would share its SQLite database. A start reads the process record, launches and writes the record under a lock on `.arf/cyoda/start.lock`, which the session's ledger service and the UI both take, and the UI launches nothing while a recorded process lives. The UI starts its instance in a process session of its own, so that Ctrl-C in its terminal does not reach an instance a session has adopted; the ledger service's instance stays in the session's process group.

`CyodaInstance.stop()` stops an adopted process as well as its own. The UI must stop only a process it launched, so the builder gives it a way to leave an adopted instance running.

## 5. Reading the record

The event log is the record (`Event` entities ordered by `seq`). The server reads the events with `arf.cyoda.ledger.read_content`, verifies the hash chain, and replays them into an in-memory `EventLedger` that takes no writes, as `CyodaLedger` does on opening. Every figure the page shows is then computed with the code the ledger service uses:

- best verified result per instance: `guards.best_verified`
- score: `pack.aggregate` over those, with the pack copy the run recorded (`.arf/packs/<name>/<pack_hash>/`)
- coverage: instances with a verified result, of the instances in the run's tier
- an ended run shows the `final_best`, `final_score`, `covered` and `instances` it recorded

`LedgerService` computes these in private methods bound to the service. The builder moves what both need into functions both call; the service's behaviour and tests do not change.

**Updates.** The server asks Cyoda for events with `seq` above the last one it holds (direct search on the `Event` model) whenever the page polls and its copy is older than one second, and replays the new ones. A gap, a repeated `seq` or a broken chain is shown on the page as a damaged record, with the `seq` it stops at; the events before it are still shown.

**Artifacts** are read from `.arf/artifacts/<aa>/<sha256>` and **packs** from `.arf/packs/`. A pack copy that is missing leaves the case readable: instance parameters and the score label are then absent, and the page says the pack copy is missing.

## 6. The page's interface to the server

All `GET`, JSON, under `/api`. Shapes are the builder's; the content is:

| Path | Gives |
| --- | --- |
| `/api/project` | project name and path, store, instance status, the last `seq`, whether the chain verified |
| `/api/cases` | one summary per run (section 7) |
| `/api/cases/<run id>` | everything the case page shows (section 8) |
| `/api/events?after=<seq>` | events after `seq`, optionally `&run=<run id>`; an empty list when there are none |
| `/api/artifacts/<sha256>` | the artifact's bytes; `?head=<n>` gives the first `n` characters when it is text |

The page polls `/api/events?after=` every two seconds. When it returns events, the page fetches the view it is showing again. The server binds to 127.0.0.1 only, serves paths under its static directory and the content-addressed artifact store only, and refuses a request whose `Host` is not a loopback name.

## 7. The overview

One list of the project's cases.

**Running** (runs in state `open`), as cards, newest first. Each card shows:

- pack, run ID, tier, mode, and how long ago it started (the time of the run's first event)
- score so far and coverage (`covered` of `instances`), as the service computes them. The score is blank until an instance has a verified score
- tokens recorded so far
- agents at work: the distinct agents holding an open attempt or an unfilled review slot
- a strip of the run's attempts by state, with a legend giving the count of each state present

**Ready for an owner decision.** The ledger records a decision when it is answered, not when it is asked, so a waiting question cannot be read from it. The UI marks a case, and names the record, when its state shows that an owner action is the next step:

- a `verified` attempt that holds the best result of its instance (accepting it is the owner's)
- a target with at least one checker draft and no frozen checker (freezing is the owner's)
- a branch target not yet approved

Only open runs are marked, since an ended run takes no owner action. The mark reads "Ready for your decision" with what is ready ("attempt-000031 is verified"), and says that it is answered in the session. It never quotes a question, because none is recorded.

The mark is a hint from state, not a record of a question. A verified result counts towards the score whether or not it is accepted, and declining to accept is not recorded, so a verified result the owner leaves unaccepted stays marked until the run ends. *(Author's call; see section 11.)*

**Completed** (runs in state `ended`), as a table, newest first: pack, run ID, tier, mode, outcome (counts of accepted results and of defects), final score, coverage, the attempts strip, duration (first to last event of the run), tokens, and when it ended. The table filters by pack and sorts by end time or score.

A click on a card or a row opens the case.

## 8. The case page

A header with pack, run ID, tier, mode, reviews required, state, and four figures: score, coverage, elapsed time and tokens. Below it, six sections on one scrolling page, with a sticky row of links to them.

1. **Result.** One row per instance of the run's tier: the instance ID, its parameters as `key value` pairs exactly as the pack gives them, the best verified score in a column headed with the pack's own name for its score (`[score].per_instance` in the manifest, such as `blocks` for covering designs), the state of the attempt that holds it, that attempt's ID and its route. Instances with nothing verified are listed with the states of their attempts. The section's heading states that name, the direction (`[score].better`) and the aggregate (`[score].aggregate`). The UI's code holds no score name of its own. Every pack declares a score, and the UI defines no result of its own: an instance whose checks gave no score is listed with the states of its attempts.
2. **Evidence.** For each verified or accepted attempt, chosen from the result table: the claim as written, the candidate (its text inline up to 1,000 characters, otherwise size and hash, with a link to the full artifact), and the chain that backs it in order: the frozen checker with its hash and draft authors; the check run with its verdict, exit code and scope; each review with its referee, assigned check and result; defects filed on any revision; the owner's acceptance, or that it is awaited.
3. **Path.** Every attempt of the run, grouped by instance by default, also by time or by agent. Each shows state, ID, route, holder, time spent and tokens. A refuted, closed or expired attempt shows why: the counterexample, the blocker as written, or that its timebox ran out. An attempt opens to its timeline: revisions, artifacts, self-checks, check runs, reviews, defects and state changes, each with its time and actor. Branch targets and their attempts are listed after the scoring target's, with the branch's statement, relation and state.
4. **Decisions.** Each recorded decision in order: the question, the options offered, the answer as given, the action taken and its time. Records that are ready for a decision (section 7) are listed last, marked as such.
5. **Cost.** Tokens by role and by agent, split into input, cache read, cache creation and output, with agent time and wall-clock time. Usage is recorded when an agent stops, so a running agent's tokens appear then; the section says so on a running case. No money figure is shown: the ledger records tokens only.
6. **Record.** The run's events, newest first: `seq`, time, actor, operation and the record it changed, with the event's full JSON on opening. It states the `seq` to which the chain is verified.

Text a participant wrote (claims, briefs, routes, blockers, root causes, questions, answers) is shown in full and as written.

Every record ID on the page links to where that record is shown.

## 9. Navigation and the other areas

The top bar holds Cases, Activity, Statistics and Instance, and the instance's status with the last `seq`. The three areas after Cases look across the project's cases; they are designed in [`2026-12-02-ui-areas-hide-remove-design.md`](2026-12-02-ui-areas-hide-remove-design.md):

- **Activity:** the record's events across cases, newest first, each naming its cases, with a filter by case.
- **Statistics:** what each pack achieved and cost, with a row for all packs, and the project's tokens by role.
- **Instance:** what the project holds: the store, the record's chain and sizes on disk, then each pack with everything a removal would take, opening to its cases.

## 10. Look

The look follows IBM's Carbon Design System: the Gray 10 theme's colour tokens, IBM Plex Sans and IBM Plex Mono, the 8 px spacing scale, square corners, a black header bar, Carbon's data-table, tag and line-tab patterns. Attempt states map onto Carbon's tag colours: green for accepted and verified, blue for in review, gray for open, red for refuted, a darker gray for closed and expired, and the warning yellow for what is ready for an owner decision. State is never shown by colour alone; every mark carries its word.

The mockup that fixed the layout is [`2026-12-02-case-ui-mockup.html`](2026-12-02-case-ui-mockup.html). Its data is invented and covering-designs is only its example.

The front end is plain HTML, CSS and JavaScript modules with no build step. Carbon's tokens are CSS custom properties in one stylesheet, and the table, tag, tab and strip components are written by hand. The fonts ship with the package, so the page needs no network. *(Author's call: Carbon's React and web-component packages need Node to build, which the plugin does not have.)*

The Impeccable skill pack (`pbakaus/impeccable`) is used for the design work: the pages are built under it, from the product record in `PRODUCT.md` and the direction contract in `.impeccable/surfaces/`, and the piece ends with its finish review and the `DESIGN.md` it writes. It is a tool of the people working on this repository, installed as a Claude Code plugin from its own marketplace (`/plugin marketplace add pbakaus/impeccable`). It is not committed here and is no part of what the `arf` plugin ships.

## 11. Decisions and calls

Decided by the owner:

- The overview and the case page come first; the six sections and their order.
- Read-only; decisions stay in the session.
- Pack-neutral.
- Carbon as the look.
- The UI works on its own, days later.
- Polling the ledger's events is enough; agents are told nothing.

The author's calls, open to change:

- "Ready for your decision" is inferred from state (section 7), because a waiting question is not recorded, and it stays lit on a verified result that is never accepted. Showing the question itself would need the coordinator to record a question before it asks, which changes the ledger and what agents are told.
- The server replays the record and computes the figures in Python; the browser renders. This keeps one definition of every figure.
- The instance stays in JWT mode and the UI uses the ledger service's client.
- File-store projects are shown too.
- No build step, hand-written components, fonts shipped.
- Brilliant is not used.
- A two-second poll.

## 12. Testing

- The view functions (case summaries, the case page's content, decision readiness) are tested against ledgers built in the test suite, including a run with no verified result, a run with a branch target, and a damaged log.
- The server is tested over HTTP against a file-store project, and against a Cyoda instance in the suite's existing Cyoda tests: attach to a running instance, start one, and recover when it is stopped.
- A test asserts that the UI sends Cyoda no request that writes.
- The pages are checked in a browser against a project with a real run, at 1280 px and 1600 px widths.

## 13. Left to the builder

- JSON shapes, module layout, and how the page's JavaScript is organised.
- How the service's scoring methods are shared (section 5) and how the UI leaves an adopted instance running (section 4).
- Whether new events are fetched by search or by listing, as `cyoda help search` allows.
- Empty states, loading states and the wording of errors, in the plain style of the plugin's messages.
- The documentation: a section in `docs/USING.md`, and a note in `docs/ledger-cyoda.md` that the UI is a second, read-only client of the instance.
