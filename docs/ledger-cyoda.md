# The ledger on cyoda-go

The ledger is stored in a local cyoda-go instance. Agents never reach it. They call the ledger service, which runs outside the session, holds the credentials and decides what each role may do. This note covers how the ledger maps onto cyoda-go and what the service has to do itself. The plugin design is in [`docs/superpowers/specs/2026-11-28-plugin-core-design.md`](superpowers/specs/2026-11-28-plugin-core-design.md).

## What cyoda-go provides

cyoda-go is an Apache-2.0 Go server: an entity database with a workflow state machine per entity model. `cyoda help <topic>` gives its documentation offline, and a running server serves the same tree at `/api/help`. [1][s1]

- **Workflows.** Each entity model has states and named transitions, with criteria evaluated before a transition fires.
- **History.** Every change and transition is recorded per entity and can be read back through the audit API.
- **Scheduled transitions.** A transition can fire after a delay. The ledger does not use this: the service fires `open → expired` itself, so that every transition passes its guards.
- **Storage.** Memory, SQLite and PostgreSQL. The plugin uses SQLite on the local machine.
- **Auth.** Mock mode accepts every request. JWT mode requires a token issued to an M2M client.

## Why the ledger service is the gate

cyoda-go has no per-role permissions. Any client token reaches every data operation of its tenant, including importing workflows. It cannot protect data from the application in front of it. Three things follow:

- **Agents get no credentials.** Only the ledger service holds the M2M client's secret, in its data directory, outside the reach of a sandboxed session.
- **JWT mode is required.** Agents have a shell. In mock mode any of them could call the local API directly.
- **The service enforces roles and guards.** It establishes each caller's role from Claude Code's own hook report, accepted only from the session process, evaluates the guards in `server/arf/ledger/guards.py` under a per-attempt lock, and only then fires the Cyoda transition.

## Mapping

| Ledger concept | cyoda-go concept |
| --- | --- |
| Run, Target, Checker, CheckerDraft, Attempt, Artifact, CheckRun, Review, Defect, Message, Usage | One entity model each, kept in step with the event log so that Cyoda's own history and workflow states show the run |
| Attempt and Target states | One workflow on each model, holding the allowed transition graph |
| Guards and the binding rule | Evaluated by the ledger service before it names the transition |
| Attempt revisions | Entity history, plus an explicit `revision` field, because the binding rule compares it directly |
| Timebox expiry | The service's own timer, which names the transition like any other |
| Event log | An `Event` entity per ledger operation, holding the hash-chained event in the format of `server/arf/ledger/filestore.py`. It is the record the ledger's state is rebuilt from |
| Export | The `Event` entities in order, written as JSON Lines |
| Artifact bytes | Outside cyoda-go, in a content-addressed store. Entities hold only the hash and URI. |

## Replay parity

An export from cyoda-go must replay through `FileLedger.replay()` under the same guards and produce the same entities. This is the test that the store does not change what the framework measures, and it runs in CI.

## Setup

The plugin's setup script finds or installs the `cyoda` binary, starts an instance on SQLite in JWT mode, creates the M2M client for the ledger service, and imports the entity models and workflows. The same script runs on a user's machine and in CI. The workflow and model definitions are written against `cyoda help workflows` and `cyoda help models`.

## Semantic search

cyoda-go's search covers field queries, sorting and asynchronous search, with no vector search. If the missed-duplicate trigger in the brief fires, embed claim text in a separate vector index keyed by Attempt ID and revision. Treat matches as suggestions for the coordinator, never as an automatic move to known.

## Sources

1. [cyoda-go on pkg.go.dev][s1]

[s1]: https://pkg.go.dev/github.com/cyoda-platform/cyoda-go
