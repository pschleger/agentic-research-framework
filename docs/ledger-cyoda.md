# The ledger on cyoda-go

The ledger is stored in a local cyoda-go instance when the `cyoda` binary is on `PATH` as the project's record is created, and in a plain event log otherwise. Agents call the ledger service, which runs inside the session and decides what each role may do; the service is the only client of the instance, which lives under `.arf/cyoda/` in the project. This note covers how the ledger maps onto cyoda-go and what the service has to do itself. The plugin design is in [`docs/superpowers/specs/2026-11-28-plugin-core-design.md`](superpowers/specs/2026-11-28-plugin-core-design.md).

## What cyoda-go provides

cyoda-go is an Apache-2.0 Go server: an entity database with a workflow state machine per entity model. `cyoda help <topic>` gives its documentation offline, and a running server serves the same tree at `/api/help`. [1][s1]

- **Workflows.** Each entity model has states and named transitions, with criteria evaluated before a transition fires.
- **History.** Every change and transition is recorded per entity and can be read back through the audit API.
- **Scheduled transitions.** A transition can fire after a delay. The ledger does not use this: the service fires `open → expired` itself, so that every transition passes its guards.
- **Storage.** Memory, SQLite and PostgreSQL. The plugin uses SQLite on the local machine.
- **Auth.** Mock mode accepts every request. JWT mode requires a token issued to an M2M client.

## Why the ledger service holds the rules

cyoda-go has no per-role permissions: any client token reaches every data operation of its tenant, including importing workflows. So the roles and guards live in the ledger service. It takes each caller's role from the stamp the plugin's hook writes into every ledger call, evaluates the guards in `server/arf/ledger/guards.py` under a lock, and only then fires the Cyoda transition. The instance runs in JWT mode with one M2M client, the ledger service's, whose secret is kept under `.arf/cyoda/`. The case UI (`arf-ui`) is a second client of the instance that only reads: it uses the same M2M client, sends no request that writes, imports no models, and takes no ledger lock.

## Mapping

| Ledger concept | cyoda-go concept |
| --- | --- |
| Run, Target, Checker, CheckerDraft, Attempt, Artifact, CheckRun, Review, Defect, Message, Usage | One entity model each, and one entity per ledger record, kept in step with the event log so that Cyoda's own history and workflow states show the run. The entity holds the record's ledger ID (`ledger_id`), the record itself, the `seq` of the event that last changed it, and that event's acting agent (`actor`), since Cyoda records the ledger service's client as the actor of every change |
| Attempt and Target states | One workflow on each model, holding the allowed transition graph. A state change in the ledger fires `to_<state>` |
| Guards and the binding rule | Evaluated by the ledger service before it names the transition |
| Attempt revisions | Entity history, plus an explicit `revision` field, because the binding rule compares it directly |
| Timebox expiry | The service's own timer, which names the transition like any other |
| Event log | An `Event` entity per ledger operation, holding its `seq`, `prev` and the hash-chained event in the format of `server/arf/ledger/filestore.py`, with the time it was recorded (`at`) inside the event. `at` is not a field of the entity, so an `Event` model locked before events carried their time takes these events unchanged. It is the record the ledger's state is rebuilt from: the entities are ordered by `seq`, and a gap or a repeated `seq` is reported as a damaged log |
| Export | The `Event` entities in order, written as JSON Lines |
| Artifact bytes | Outside cyoda-go, in a content-addressed store. Entities hold only the hash and URI. |

## Writing an event

`seq` is a unique key of the `Event` model, so cyoda-go never holds two events with the same `seq`. Provisioning declares the key before it locks the model, and refuses an instance whose locked `Event` model lacks it, naming its `.arf/cyoda` directory: a locked model takes no keys, so that instance must be replaced. A create whose answer is lost (a timeout or a dropped connection), or that cyoda-go refuses because the `seq` is taken, is settled by reading back the event stored at that `seq`. If it is the event being written, the write counts as done. If no event is stored there after a lost answer, the operation is refused and memory does not change. A create that timed out may still commit after that read; the next event then takes the same `seq`, cyoda-go refuses it, and the ledger halts as below, so the log never holds two events at one `seq` and reopening the ledger takes up the late event. In every other case, the ledger cannot be sure its memory and the log agree: it refuses that operation and every later write, naming the cause, until it is opened again from the log. Reads go on working.

When the instance stops answering during a call, the service closes the ledger and says that the step may or may not have been recorded. The next call opens the ledger again from the log, starting cyoda-go again, and `run_state` then shows whether the step was recorded.

## Content and large content

An event or a record is kept as its JSON text, with every non-ASCII character escaped, in a string field. cyoda-go then stores it exactly, whatever it holds: quotes, newlines, NUL, unpaired surrogates or very long text. No reshaping of values by cyoda-go reaches the ledger.

cyoda-go refuses any single write over 10 MiB. No ledger event or record is refused for its size. Text whose JSON would carry more than a threshold (4 MiB by default) is split into pieces, and each piece is the string payload of one edge message. The entity then holds, in place of the inline text, the message IDs in order, the number of chunks, the total length in characters and the SHA-256 of the whole text. Inline and chunked content are two forms of the same fields (`record`, `chunks`, `chunk_count`, `length`, `sha256`), and every model's sample shows both.

The chunks are written first and the entity that names them last. For the event log, the `Event` entity is the commit point: a failure before it leaves only messages nothing names, and the operation is refused with nothing changed. On reading, the chunks are joined in order and checked against the length and hash. A missing chunk or a mismatch is reported as a damaged log.

## When an entity falls behind

The event log is the record, so an operation whose `Event` entity is stored has happened. If the record's own entity cannot be written afterwards, the operation still succeeds, the entity is counted as behind (`CyodaLedger.behind()`) and a warning is logged. `CyodaLedger.resync()` runs whenever the ledger is opened, and can be called at any time. An entity it cannot read, a kind it cannot list or a stray entity without `ledger_id` is logged and left behind; it never stops a sound event log from opening. It reads the entities cyoda-go holds and writes each version an entity has missed, in order, firing the transitions between them, so that the entity's history in cyoda-go follows the event log.

## Removing a pack

When a pack is removed, the service deletes its entities and replaces the event log from the first changed event on. First the chunk messages of the Event entities that do not hold the new log's event at their seq are deleted, then those entities; the new events are created in order; then, for each kind the removal names, the chunk messages and the entities of the removed records are deleted. Each remaining record is left with one entity, brought up to date with the new log; one that cannot be written then is behind, as after any write, and is brought up to date when the ledger next opens. The steps are repeatable, so a removal that stopped is completed when the project's record is next opened.

cyoda-go deletes logically. The instance's database keeps the history of the deleted entities and does not shrink. The chunk messages of earlier versions of a deleted entity stay in the instance, reachable only by their IDs.

## Replay parity

An export from cyoda-go must replay through `FileLedger.replay()` under the same guards and produce the same entities. This is the test that the store does not change what the framework measures, and it runs in CI.

## Provisioning

The first ledger call in a project creates its record. When `cyoda` is on `PATH` then, and `ARF_STORE=file` does not choose the file store instead, the service provisions an instance under `.arf/cyoda/`: a signing key, the database on SQLite, the M2M client for the ledger service with its secret, and the entity models and workflows, on ports chosen free and kept in `.arf/cyoda/ports.json`. The record keeps its store from then on. The service starts the instance when it opens the record and stops it when the session ends; a later session starts it again. The same code provisions on a user's machine and in CI. The workflow and model definitions are written against `cyoda help workflows` and `cyoda help models`.

## Semantic search

cyoda-go's search covers field queries, sorting and asynchronous search, with no vector search. If the missed-duplicate trigger in the brief fires, embed claim text in a separate vector index keyed by Attempt ID and revision. Treat matches as suggestions for the coordinator, never as an automatic move to known.

## Sources

1. [cyoda-go on pkg.go.dev][s1]

[s1]: https://pkg.go.dev/github.com/cyoda-platform/cyoda-go
