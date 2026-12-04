# Removing a Pack Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The owner can remove a finished pack from a project in a session: its records and events leave the record, its files leave the disk, and the remaining record verifies and carries one event saying what was removed.

**Architecture:** A removal is prepared in full before anything changes: the remaining events are replayed into a fresh in-memory ledger, one `remove_pack` event is appended, and the result (the new log, what to delete) is written to a journal under `.arf/removal/`. Carrying it out is one idempotent function per store, run by the tool and again on the next opening of the project if the journal is still there. The service is closed while the store is rewritten and reopened on the new log.

**Tech Stack:** Python 3 standard library (`server/arf`, run with `uv`), pytest; cyoda-go 0.9.1 over HTTP for the Cyoda store; the plugin's skills as Markdown.

**Spec:** `docs/superpowers/specs/2026-12-02-ui-areas-hide-remove-design.md`, section 9 (and section 10's calls). This is piece 3 of 3.

## Global Constraints

- What belongs to a pack is `holdings.partition` / `pack_records` / `pack_events` / `named_hashes`; paths come from `holdings.paths` and `holdings.artifact_path`. No second rule anywhere.
- A removal ends in one of two states, not done or done. An interruption at any point is completed when the project's record is next opened, in either store, before anything else reads the record.
- Nothing outside the project directory is deleted; no symbolic link is followed or deleted through; nothing is deleted that the plan shown to the owner did not list.
- The tool refuses, with the reason, when a run of the pack is open, when a path to delete is a symbolic link or resolves outside the project, when an earlier removal is not yet completed, and when the remaining events do not replay under the ledger's rules.
- Remaining events keep their content and their recorded times (`at`); they are numbered from 1 without gaps and each `prev` is computed again. Record IDs are never reused.
- An artifact file is deleted only when no remaining record names it.
- Working directories the record does not know are deleted only when the owner confirmed them by path; a candidate is a directory named exactly after one of the pack's target or run IDs, one or two levels below the project root, outside `runs/` and `.arf/`, never its parent.
- In Cyoda a removal deletes logically (cyoda-go 0.9.1 keeps the history of deleted entities); that is accepted. Agents never call Cyoda: the ledger service does.
- The UI stays read-only.
- Docs describe things as they stand: no change narrative.
- Tests from `server/`: `uv run pytest <path> -q`. Cyoda tests need the `cyoda` binary; they use the suite's own instance (`new_tenant` fixture). Never start, stop or signal any other `cyoda` process, and never a pid you did not start.
- Each commit: one plain imperative sentence, a blank line, `Co-Authored-By: Claude Fable 5.2 <noreply@anthropic.com>`. No push.

## Review Focus

1. Removing a pack while a run of another pack is open and its agents hold record IDs: those IDs still resolve afterwards, and the open run's next event chains onto the new log. (Tasks 2 and 3.)
2. A second removal after a first: the first `remove_pack` event stays in the log, its counter and counted messages still hold, and the log still replays. (Task 1 and task 2.)
3. The session that removes a pack was attached to one of its runs, or `.arf/session.json` names one: afterwards the session is attached to nothing, `status` answers, and its next messages are not recorded against a run that is gone. (Task 3.)
4. A file to delete is already gone, or cannot be deleted: the removal is still done, and the answer lists the paths that remain. (Task 3.)
5. A pack whose source directory or pack copies are already missing, or that has no run at all (only a registered copy): `removal_plan` says what there is; `remove_pack` removes what there is. A name that is no pack in the record and has no directory is refused. (Tasks 2 and 3.)

## File Structure

- `server/arf/ledger/eventstore.py`: the `remove_pack` operation, the ID counter's floor, the counted messages kept, `MemoryLedger`.
- `server/arf/removal.py` (new): preparing a removal (pure), the journal, carrying out on the file store, deleting files.
- `server/arf/cyoda/removal.py` (new): carrying out on Cyoda. `server/arf/cyoda/client.py`: delete calls.
- `server/arf/ledger/filestore.py`: replacing the log file.
- `server/arf/project.py`: completing a pending removal on open; `Project.remove`.
- `server/arf/service.py`, `server/arf/tools.py`, `server/arf/mcp_server.py`: the two tools; the session's attachment after a removal.
- `server/arf/ui/source.py`, `server/arf/ui/static/activity.js`: the UI reads a rewritten record again.
- `skills/remove-pack/SKILL.md` (new), `skills/run/SKILL.md`, `docs/USING.md`, `docs/ledger-cyoda.md`, the design documents' tool table and counts.

---

### Task 1: The `remove_pack` operation in the log

**Files:**
- Modify: `server/arf/ledger/eventstore.py`, `server/arf/cyoda/ledger.py` (`changed_records`; `_Replayed` may become `MemoryLedger`), `server/arf/service.py` (`counted_messages`)
- Test: `server/tests/ledger/test_eventstore.py`, `server/tests/ledger/test_chain.py`, `server/tests/test_usage.py`, `server/tests/test_replay.py`, `server/tests/cyoda/test_parity.py`

**Interfaces:**
- Produces:
  - `EventLedger.pack_removed(pack: str, removed: dict, decision: dict, counter: int, counted: dict[str, list[str]], actor: Actor) -> None`: logs one event `{"op": "remove_pack", "kind": "Pack", "id": pack, "removed": removed, "decision": decision, "counter": counter, "counted": counted}` (plus `seq`, `prev`, `actor`, `at`). It changes no record; it raises the ID counter to at least `counter` and keeps `counted`. Role: `human_owner` only.
  - `EventLedger.counted(transcript: str) -> set[str]`: the message IDs every `remove_pack` event in the log kept for that transcript.
  - `eventstore.MemoryLedger(events=(), clock=time.time)`: an `EventLedger` that loads the given events and keeps new ones in memory only.
  - `removed` has the keys `runs: [id]`, `targets: [id]`, `events: int`, `records: {kind: int}`.
  - `service.counted_messages(transcript, run_id=None)`: with `run_id` None the answer also holds `ledger.counted(transcript)`.

- [ ] **Step 1: Failing tests.**

```python
# test_eventstore.py (the `ledgers` fixture runs each test on the file store and on Cyoda)
def test_a_removal_event_changes_no_record_and_replays_as_itself(ledgers):
    # some records; export before; pack_removed(...); every query equals before;
    # reopen the store: export() equals the export before reopening, event for event
def test_ids_issued_after_a_removal_event_are_above_its_counter(ledgers):
    # counter=500 in the event; the next created record's id ends in 000501; also after reopening
def test_the_counted_messages_of_removal_events_add_up(ledgers):
    # two events with counted {"t1": ["a","b"]} and {"t1": ["c"], "t2": ["d"]}: counted("t1") == {"a","b","c"}
def test_only_the_owner_removes_a_pack(ledgers)          # coordinator -> GuardError, nothing logged
def test_a_memory_ledger_replays_and_keeps_new_events_in_memory()
# test_chain.py
def test_a_log_with_a_removal_event_verifies()
# test_usage.py
def test_messages_a_removed_pack_counted_are_not_counted_again(svc):
    # a transcript with three messages; a removal event keeping two of their ids;
    # new_usage(...) for an open run reads only the third
# test_replay.py
def test_an_export_with_a_removal_event_loads(svc, tmp_path)
# cyoda/test_parity.py
def test_a_removal_event_in_cyoda_replays_through_the_file_ledger(svc, tmp_path)
```

- [ ] **Step 2: Run, see them fail** — `uv run pytest tests/ledger tests/test_usage.py tests/test_replay.py tests/cyoda/test_parity.py -q`.

- [ ] **Step 3: Implement.** `replay` gains the branch for `remove_pack`, calling `pack_removed` with the event's own fields, so the event it stores is the given one (replay stores what `_log` rebuilds; a field `_log` is not given is lost). The ID counter is `max(counter, highest ID stored)`. In the Cyoda ledger, `changed_records` gives nothing for this operation (there is no `Pack` model, and no record changed). The `Event` entity's `kind` and `ledger_id` hold `"Pack"` and the pack's name.

- [ ] **Step 4: Run** the command of step 2 plus `tests/conformance tests/ui -q` — PASS (the UI replays records too: an event of kind `Pack` belongs to no case).

- [ ] **Step 5: Commit** — "Give the log an operation that records a pack's removal and keeps IDs and counted messages from being reused".

---

### Task 2: Preparing a removal

**Files:**
- Create: `server/arf/removal.py`
- Test: `server/tests/test_removal.py` (new)

**Interfaces:**
- Consumes: `holdings.partition`, `pack_records`, `pack_events`, `named_hashes`, `paths`, `artifact_path`; `MemoryLedger`; `EventLedger.pack_removed`.
- Produces (pure: nothing here writes or deletes):
  - `removal.plan(ledger, root: Path, pack: str) -> dict`:

```python
{"pack": str,
 "known": bool,                         # the record holds it, or packs/<pack> or .arf/packs/<pack> exists
 "runs": [{"id", "tier", "state", "hidden": bool, "ended_at": str | None}],
 "events": int, "records": {kind: int},
 "artifacts": int,                      # files that would be deleted (named by no remaining record)
 "kept_artifacts": int,                 # named by this pack and by a remaining record
 "paths": [{"path": str (relative to root), "kind": "source"|"copies"|"run", "bytes": int | None}],  # existing ones
 "candidates": [str],                   # relative paths of working directories the owner may confirm
 "refusals": [str]}                     # reasons a removal would be refused now; empty when it can go
```
  - `removal.prepare(ledger, root: Path, pack: str, also: list[str], decision: dict, actor: Actor, clock) -> Removal` with `Removal` a dataclass: `pack: str`, `events: list[dict]` (the complete new log, the `remove_pack` event last), `first_changed: int` (the first `seq` of the old log that is not kept as it is; old length + 1 when only the new event is added), `removed: dict[str, list[str]]` (record IDs by kind), `paths: list[str]` (relative; the plan's paths and the confirmed candidates), `artifacts: list[str]` (hashes to delete), `summary: dict` (the event's `removed`). Raises `GuardError` with the reason for every refusal of the Global Constraints, for an `also` entry that is not one of the plan's candidates, and for a pack that is not `known`.

- [ ] **Step 1: Failing tests** (the `svc` fixture; `add_pack` and `review_run` from `helpers` build a second pack; interleave the two packs' work):

```python
def test_the_plan_lists_what_a_removal_takes(svc, ...)                 # counts equal holdings'; paths exist; no refusals
def test_an_open_run_of_the_pack_is_a_refusal(svc)                     # plan["refusals"] names the run; prepare raises
def test_the_new_log_verifies_and_holds_no_event_of_the_pack(svc)
def test_the_other_packs_records_are_unchanged(svc):
    # MemoryLedger(removal.events): every kind's query for the other pack equals the old ledger's, record for record
def test_remaining_events_keep_their_content_and_times(svc):
    # each remaining event minus seq/prev equals its original minus seq/prev; seq runs 1..n; prev chains
def test_the_last_event_says_what_was_removed(svc):
    # op remove_pack, id == pack, removed == summary, decision as given, counter >= every id number in the old ledger
def test_counted_messages_of_the_removed_runs_are_kept(svc)            # usage with message_ids on the pack's run
def test_shared_artifacts_stay(svc):
    # the same bytes submitted in both packs: not in removal.artifacts; counted in plan["kept_artifacts"]
def test_candidates_are_id_named_directories_only(svc, tmp_path):
    # checkers/<target id>/ and probes/<target id>/ and <run id>/ are candidates; checkers/ is not;
    # runs/<run id> is a path, not a candidate; .arf/x/<target id> is not; a symlink named after an id is not
def test_also_must_be_a_candidate(svc)                                 # "checkers" or "../x" -> GuardError
def test_a_symlinked_path_is_refused(svc)                              # packs/<pack> replaced by a symlink
def test_an_unknown_pack_is_refused(svc)
def test_a_pack_with_no_run_can_go(svc)                                # registered copy and source only
def test_a_second_removal_keeps_the_first_removal_event(svc)
def test_removing_one_pack_while_another_has_an_open_run(svc)          # prepare succeeds; the open run's records intact
def test_events_that_do_not_replay_without_the_pack_are_refused(...)   # monkeypatch MemoryLedger replay to raise GuardError
```

- [ ] **Step 2: Run, see them fail** — `uv run pytest tests/test_removal.py -q`.

- [ ] **Step 3: Implement.** The new log is made by replaying the remaining events (old order) into a `MemoryLedger` and calling `pack_removed` on it with the given clock; `removal.events` is its `export()`. `counter` is the highest ID number among all records of the old ledger and the counters of earlier removal events. `counted` maps each transcript to the message IDs of the removed runs' `Usage` records. `artifacts` is `named_hashes(removed) - named_hashes(every remaining pack's records)`, restricted to hashes `holdings.artifact_path` accepts. Sizes in the plan use a plain walk that follows no link.

- [ ] **Step 4: Run** `uv run pytest tests/test_removal.py tests/test_holdings.py -q` — PASS.

- [ ] **Step 5: Commit** — "Prepare a pack's removal in full before anything changes".

---

### Task 3: Carrying a removal out on the file store, and the tools

**Files:**
- Modify: `server/arf/removal.py`, `server/arf/ledger/filestore.py`, `server/arf/project.py`, `server/arf/service.py`, `server/arf/tools.py`, `server/arf/mcp_server.py`
- Test: `server/tests/test_removal.py`, `server/tests/test_project.py`, `server/tests/test_mcp_server.py`, `server/tests/test_tools.py`, `server/tests/conformance/test_rules.py`

**Interfaces:**
- Consumes: `removal.plan`, `removal.prepare`, `Removal` (task 2).
- Produces:
  - Journal: the directory `.arf/removal/` with `journal.json` (`{"format": 1, "pack", "store": "file"|"cyoda", "first_changed", "removed", "paths", "artifacts"}`) and `events.jsonl` (the new log). `removal.write_journal(arf: Path, removal: Removal, store: str) -> None` writes both through a temporary directory and one rename, with fsync. `removal.pending(arf) -> dict | None` reads the journal.
  - `removal.replace_file_log(arf: Path) -> None`: puts the journal's `events.jsonl` in place of `.arf/ledger/events.jsonl` (write beside, fsync, `os.replace`, fsync the directory). Idempotent.
  - `removal.delete_files(root: Path, journal: dict) -> list[str]`: deletes the journal's paths and artifact files, each checked again through `holdings.paths` / `artifact_path` and refused if it is a symbolic link or outside the project; returns the relative paths that remain. Idempotent.
  - `removal.complete(root: Path, arf: Path, replace_log: Callable[[dict, list[dict]], None]) -> list[str] | None`: with a pending journal: `replace_log(journal, events)`, `delete_files`, remove `.arf/removal/`; returns what remains, or None when nothing was pending.
  - `Project.open()`: after taking the lock and before constructing the ledger, completes a pending removal for the store (file store here; task 4 adds Cyoda). `Project.remove(removal: Removal) -> list[str]`: writes the journal, closes the service and ledger (keeping the lock), completes, forgets `session.json`'s run if it was removed, and leaves the project ready to open again.
  - Service: `removal_plan(actor, pack) -> dict` for the coordinator and the owner; `remove_pack(actor, pack, also, decision) -> Removal` for the owner (`_decision_given`, then `removal.prepare`): it prepares and changes nothing.
  - Tools: `removal_plan` (`pack`); `remove_pack` (`pack`, `also`: list of strings, `decision`), an owner tool, whose call prepares through the service and carries out through the project, answering `{"pack", "removed": summary, "remaining_paths": [str], "events": new length}`. After it, a session attached to a removed run is attached to none.

- [ ] **Step 1: Failing tests.**

```python
# test_removal.py
def test_a_removal_leaves_a_record_without_the_pack(project_with_two_packs):
    # through Project: remove; reopen: the other pack's records equal before; chain verifies; no event of the pack;
    # packs/<pack>, .arf/packs/<pack>, runs/<its runs> gone; the other pack's files and shared artifacts there;
    # the pack's own artifact files gone; .arf/removal gone
def test_confirmed_working_directories_go_and_others_stay(...)
def test_an_interruption_after_the_journal_is_completed_on_open(...):
    # write_journal, then nothing; Project(...).open(): the record is the new one, files gone, journal gone
def test_an_interruption_after_the_log_is_replaced_is_completed_on_open(...)
def test_an_interruption_while_deleting_files_is_completed_on_open(...)   # delete_files raises midway via monkeypatch
def test_completing_twice_changes_nothing(...)
def test_a_file_that_cannot_be_deleted_is_reported_and_the_removal_stands(...)  # monkeypatch rmtree for one path
def test_a_path_swapped_for_a_symlink_after_the_journal_is_not_followed(...)   # the link stays; its target untouched; reported
def test_a_pending_removal_refuses_another(...)                           # prepare/plan say so while .arf/removal exists
def test_ids_after_a_removal_are_new(...)                                 # start a run on the other pack: ids above the old highest
def test_the_open_run_of_another_pack_goes_on(...)                        # its attempt can still be submitted after the removal
# test_mcp_server.py
async def test_remove_pack_through_the_session(...)       # removal_plan then remove_pack; status lists no run of the pack
async def test_a_session_attached_to_a_removed_run_is_attached_to_none(...)
# test_project.py
def test_session_json_forgets_a_removed_run(...)
```

`conformance/test_rules.py`: add both tools to `TOOL_TABLE`; the parametrised stamp test must pass for them (a call with a role the tool is not for changes nothing).

- [ ] **Step 2: Run, see them fail.**

- [ ] **Step 3: Implement.** Order within `Project.remove`: journal, close, replace the log, delete files, remove the journal. The service's `remove_pack` runs under the service lock like every tool; the carrying out happens in the tools layer with the session's opening lock held, so no other call opens the project in between (see how `mcp_server.Session` closes and reopens a halted ledger). Deleting uses `shutil.rmtree` for directories and `unlink` for files, never through a link; an empty `.arf/artifacts/<aa>/` directory is removed.

- [ ] **Step 4: Run** `uv run pytest tests/test_removal.py tests/test_project.py tests/test_mcp_server.py tests/test_tools.py tests/conformance tests/service -q` — PASS. `tests/test_plugin_files.py` fails on the new owner tool until task 6; that is expected.

- [ ] **Step 5: Commit** — "Carry a pack's removal out on the file store through a journal, with the two tools for it".

---

### Task 4: Carrying a removal out on Cyoda

**Files:**
- Create: `server/arf/cyoda/removal.py`
- Modify: `server/arf/cyoda/client.py`, `server/arf/project.py`
- Test: `server/tests/cyoda/test_removal.py` (new), `server/tests/cyoda/test_instance.py` (the client's new calls)

**Interfaces:**
- Consumes: the journal and `removal.complete` (task 3); `CyodaLedger`, `read_content`.
- Produces:
  - `CyodaClient.delete(entity_id) -> None` (`DELETE /entity/{id}`), `delete_where(model, condition) -> int` (`DELETE /entity/{model}/1` with a condition body; one transaction), `delete_messages(ids) -> None` (`DELETE /message` with the IDs; a missing message is not an error).
  - `cyoda.removal.replace_log(client, journal: dict, events: list[dict], chunk_threshold=DEFAULT_CHUNK_THRESHOLD) -> None`, idempotent, in this order: (1) delete every `Event` entity with `seq >= first_changed`, and the chunk messages they name; (2) create the new log's events from `first_changed` on, as the ledger's `_append_event` stores them; (3) delete the entities of the removed records (every entity whose `kind` and `ledger_id` are in `journal["removed"]`), and their chunk messages; (4) bring the remaining record entities in line with the new log, so that a `CyodaLedger` opened afterwards finds every record at its new `seq` and nothing behind.
  - `Project.open()` on the Cyoda store: after the instance is provisioned and before `CyodaLedger` is constructed, completes a pending removal with `replace_log`.

- [ ] **Step 1: Failing tests** (`new_tenant`; build the service on `CyodaLedger` as `test_parity.py` does; two packs):

```python
def test_a_removal_in_cyoda_leaves_a_record_without_the_pack(...):
    # prepare; write_journal; complete with cyoda replace_log; a new CyodaLedger on the tenant:
    # export() == removal.events; every remaining record equals before; .resynced is empty / nothing behind;
    # no entity of any kind has a ledger_id of a removed record; Event entities are exactly seq 1..n
def test_it_replays_through_the_file_ledger_afterwards(...)       # assert_replays_through_the_file_ledger
def test_replace_log_twice_changes_nothing(...)
@pytest.mark.parametrize("stop_after", ["events_deleted", "some_events_created", "all_events_created", "some_records_deleted"])
def test_an_interrupted_replacement_is_completed_by_running_it_again(..., stop_after):
    # make the client raise at that point (count calls); run replace_log again with a fresh client: same end state
def test_large_events_and_records_lose_their_chunks(...)          # chunk_threshold small: removed events' and records' messages are gone (404)
def test_the_ledger_goes_on_after_a_removal(...)                  # append on the reopened ledger: seq n+1, UNIQUE key holds
def test_project_open_completes_a_pending_removal_in_cyoda(...)   # if Project can be pointed at the suite's instance; else at the cyoda.removal level, say so
```

`test_instance.py`: `delete`, `delete_where` with a `$.seq` condition, `delete_messages` with one missing ID.

- [ ] **Step 2: Run, see them fail** — `uv run pytest tests/cyoda/test_removal.py -q`.

- [ ] **Step 3: Implement.** Facts from `cyoda help crud`, `models`, `messages` (0.9.1): `DELETE /api/entity/{entityId}`; `DELETE /api/entity/{entityName}/{modelVersion}` with an optional condition body in the search DSL is one atomic transaction without `transactionSize`; a unique-key value freed by a committed delete can be taken by a later create (the suite's `TenantPool` relies on it); `DELETE /api/message` takes a JSON array of IDs and is not transactional. Entities are found by listing a model and reading `ledger_id`/`seq` from the data, as the ledger does; chunk IDs are read from the entities before they are deleted. Step (4): read how `CyodaLedger.resync` and `_sync` decide that an entity is behind (the `seq` each record entity carries is the old numbering after a removal) and make the entities match the new log, by updating each remaining record entity whose last event changed number, or by deleting and creating it; whichever is done, the first test's "nothing behind" must hold on a plain reopen. Read `cyoda help` for anything not stated here; do not guess an endpoint.

- [ ] **Step 4: Run** `uv run pytest tests/cyoda tests/test_removal.py tests/test_project.py -q` — PASS.

- [ ] **Step 5: Commit** — "Carry a pack's removal out on Cyoda, replacing the events and deleting the pack's entities".

---

### Task 5: The UI reads a rewritten record again

**Files:**
- Modify: `server/arf/ui/source.py` (`UiProject.record`), `server/arf/ui/record.py` if a helper is needed, `server/arf/ui/static/activity.js`
- Test: `server/tests/ui/test_source.py`, `server/tests/ui/test_record.py`

**Interfaces:**
- Produces: `UiProject.record()` notices that the record it holds is no longer a prefix of the stored one and reads it again from the start: it fetches from `last_seq - 1`, so the answer's first event is the stored event at `last_seq`; if that event is missing or differs from the one held, the record is read from 1. A stored log with a gap during a Cyoda replacement is shown as a read problem and read again on the next call.

- [ ] **Step 1: Failing tests** (`test_source.py`, with the file store and the fake clock):

```python
def test_a_shorter_record_is_read_again(tmp_path)             # write 10 events, read; rewrite the file with 6 other-chained events; next read holds the 6
def test_a_record_of_equal_length_with_other_events_is_read_again(tmp_path)
def test_a_longer_rewritten_record_is_read_again_at_once(tmp_path)   # no shrinking one event per call, no "altered" problem
def test_a_record_that_only_grew_is_extended(tmp_path)        # the held Record object's events are a prefix; no full re-read (count parse calls)
def test_after_a_removal_the_ui_shows_the_new_record(...)     # removal through Project on a demo; UiProject.record() then has no run of the pack
```

- [ ] **Step 2: Run, see them fail.**

- [ ] **Step 3: Implement.** In `activity.js`, when the project's `last_seq` is lower than the highest loaded `seq`, the loaded events are dropped before the newest page is merged (the page already reads again when `last_seq` goes down).

- [ ] **Step 4: Run** `uv run pytest tests/ui -q` — PASS.

- [ ] **Step 5: Commit** — "Read the record again in the UI when it was rewritten under it".

---

### Task 6: The `/arf:remove-pack` skill and the documents

**Files:**
- Create: `skills/remove-pack/SKILL.md`
- Modify: `skills/run/SKILL.md` ("Putting a decision to the owner"; the count of owner decisions), `docs/USING.md`, `docs/ledger-cyoda.md`, `docs/superpowers/specs/2026-11-28-plugin-core-design.md` (the tool table rows and the counts), `docs/superpowers/specs/2026-12-02-ui-areas-hide-remove-design.md` (status line), `README.md` (the skills)
- Test: `server/tests/test_plugin_files.py`

**Interfaces:**
- Consumes: the tools `removal_plan(pack)` and `remove_pack(pack, also, decision)` and their answers (task 3).

- [ ] **Step 1: Failing tests** in `test_plugin_files.py`: `"remove-pack"` in `SKILLS`; the skill names `` `removal_plan` `` and `` `remove_pack` ``, `also`, `decision`, and the words "cannot be taken back"; the guide names `/arf:remove-pack`; `docs/ledger-cyoda.md` says that the service deletes entities when a pack is removed.

- [ ] **Step 2: Run, see them fail.**

- [ ] **Step 3: Write.** Read `skills/hide-case/SKILL.md` and match its form. Frontmatter: `name: remove-pack`; `description: Remove a finished pack from the project with everything it holds: its cases, their record, artifacts and files. It cannot be taken back.`; `argument-hint: "<pack>"`; `disable-model-invocation: true`. Steps:
  1. Without a pack name: `status` lists the packs; ask which.
  2. Call `removal_plan(pack)`. If `known` is false, or `refusals` is not empty, tell the owner each reason and stop (an open run is ended with `/arf:run` first).
  3. Show the owner the whole plan: the cases with tier, state and end time; the number of events and of records by kind; the artifact files that go and the number kept because another pack names them; every path with its size.
  4. Name each candidate working directory by its path and ask which of them to delete as well; a path the owner does not name stays.
  5. Say what cannot be undone: the removal cannot be taken back; reports and exports written earlier still replay on their own and no longer match the project's record; an earlier export of another pack's run still holds this pack's events; in Cyoda the database keeps the history of the deleted entities and does not shrink.
  6. Ask the owner to confirm by typing the pack's name. Then call `remove_pack` with `pack`, `also` (the confirmed paths, an empty list for none) and `decision` (`question`, the owner's `answer` exactly as given, `shown`).
  7. Report what was removed and any `remaining_paths` the owner must delete by hand. A refusal's message says why; tell the owner and stop.

  `skills/run/SKILL.md` gains one paragraph for `remove_pack` in "Putting a decision to the owner", pointing to the skill, and its count of owner decisions and tools follows. `docs/USING.md`: a section on removing a pack: what it is for, what goes, what it does to earlier exports, the working directories, that it cannot be taken back. `docs/ledger-cyoda.md`: the service deletes entities when a pack is removed; deletion in cyoda-go is logical. The design documents' tool table, counts and status line say what stands.

- [ ] **Step 4: Run** `uv run pytest tests/test_plugin_files.py -q` — PASS.

- [ ] **Step 5: Commit** — "Add the remove-pack skill and describe removing a pack in the guide".

---

## After the tasks

The whole suite once, `uv run pytest -q` from `server/`. The session tests of task 3 and the Cyoda tests of task 4 are the end-to-end check; a removal in a real session on a real project is the owner's to try.
