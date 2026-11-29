# Ledger Core and Spikes Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Settle the four unknowns that can change the design, and build the deterministic core of the ledger service: the entity model, guards, pack manifests, verifier and role-facing service, all running on the file ledger with no model and no Cyoda.

**Architecture:** A Python package `arf` under `server/`. `arf.ledger` holds the store-independent model, guards and the file ledger. `arf.pack`, `arf.selftest` and `arf.verifier` handle packs and checker execution. `arf.service.LedgerService` exposes one method per tool in the design's tool table and takes an already-established `Actor`. The MCP server, hooks, Cyoda store, setup script, skills and agents wrap this core and are covered by the next plan, written once the spikes report.

**Tech Stack:** Python 3.11+, standard library only at runtime (`tomllib`, `hashlib`, `subprocess`), `uv` for running, `pytest` for tests, GitHub Actions.

**Spec:** `docs/superpowers/specs/2026-11-28-plugin-core-design.md`, with `docs/BRIEF.md` sections 2 to 4.

## Global Constraints

- Python 3.11 or later. No runtime dependency outside the standard library in this plan.
- All commands run from the repository root as `uv run --project server ...`.
- No test interacts with a model. Every test in this plan is deterministic and runs in CI.
- Do not write a checker or oracle for `packs/covering-designs` or `packs/event-totals`. Those are written blind by checker-author agents. Tests use the toy pack in `server/tests/fixtures/toy-pack/`.
- Roles: `human_owner`, `coordinator`, `worker`, `referee`, `checker_author`, `service`. `service` is the ledger service acting for itself.
- Verdicts: `accepted`, `unmet`, `rejected_with_counterexample`, `malformed`, `alarm`, `error`. Only `accepted` supports promotion to verified.
- Modes: `hands_on`, `checkpoint`, `autonomous`.
- No length limit on any ledger field. Never truncate stored content.
- Checker and reproduce commands are run as argv lists, never through a shell.
- Documentation and comments describe things as they stand: no change history, no attribution of decisions.
- Work on branch `plugin-core`. Commit after each task.

## Review Focus

1. Two workers claim the same attempt: the second is refused and the first keeps it. (Task 10)
2. A checker that hangs, prints non-JSON, or exits with an unmapped code: the outcome is verdict `error` with full output stored, and the service keeps running. (Task 8)
3. A candidate that is empty or not valid UTF-8: it is stored and checked byte for byte with no decode error. (Tasks 8, 10)
4. `events.jsonl` whose last line was cut off by a crash: opening the ledger raises an error naming the line, and never silently drops state. (Task 5)
5. An instance parameter containing spaces or shell metacharacters: it reaches the checker as one argv element. (Task 6)

---

## Part A: Spikes

Each spike is throwaway code under `spikes/<name>/`, which is listed in `.gitignore`. Its deliverable is a findings file under `docs/spikes/` stating the question, the method, the observed result and the consequence for the design. If a spike selects a fallback, edit the design document so it describes the selected mechanism. Part B does not depend on Part A.

### Task 1: Spike — local Cyoda under JWT auth from a script

**Files:** Create `docs/spikes/cyoda-jwt-setup.md`.

- [ ] Read `cyoda help quickstart`, `cyoda help config auth`, `cyoda help auth clients`, `cyoda help cli token`, `cyoda help models`, `cyoda help workflows`.
- [ ] Write a shell script that, with no manual step: starts `cyoda` on SQLite in a temporary data directory with `CYODA_IAM_MODE=jwt` on non-default ports; signs an admin token with `cyoda token`; creates one M2M client; obtains a token with `client_credentials`; registers a model named `Attempt`; imports a two-state workflow; creates an entity and fires a named transition; reads the entity's audit history.
- [ ] Confirm that an unauthenticated request to the entity API is refused.
- [ ] Run the same script in a GitHub Actions job on `ubuntu-latest` on a scratch branch, installing with `install.sh` using `CYODA_VERSION` pinned and `CYODA_COSIGN_VERIFY=required`.
- [ ] Write the findings file: the exact environment variables and commands that worked, start-up time, and anything that differs between macOS and the runner. A failure here stops Part B's successor plan; report it.
- [ ] Commit the findings file.

### Task 2: Spike — hook-stamped identity on MCP tool calls

**Files:** Create `docs/spikes/hook-identity.md`.

- [ ] Build a throwaway plugin with: a stdio MCP server exposing one tool `echo(_actor, text)` that returns its raw arguments; a `PreToolUse` hook matching that tool that logs its full input payload to a file and returns `hookSpecificOutput.updatedInput` with `_actor` set from the payload's `agent_id` and `agent_type`; one plugin agent `probe` whose `tools` lists only the echo tool.
- [ ] Load it with `claude --plugin-dir` and call the tool from the main session and from the `probe` subagent, including a call where the model supplies its own `_actor`.
- [ ] Record: whether `agent_id` and `agent_type` appear for the plugin subagent and are absent for the main session; the exact `agent_type` string for a plugin agent; whether `updatedInput` reaches the MCP server; whether a model-supplied `_actor` is overwritten; whether the plugin agent's `tools` restriction held.
- [ ] If `updatedInput` does not reach MCP tools, test the fallback: a `SubagentStart` hook returning `additionalContext` with a token, and confirm the subagent can pass it.
- [ ] Write the findings file and commit it.

### Task 3: Spike — a human click the model cannot bypass

**Files:** Create `docs/spikes/human-gate.md`. Needs the owner at the keyboard.

- [ ] With the official Python MCP SDK, expose a tool whose definition carries `_meta` `"anthropic/requiresUserInteraction": true`.
- [ ] Call it in default mode, in `bypassPermissions` mode, and with `claude -p`. Record whether a prompt appears each time and whether the headless call is denied.
- [ ] If the flag is not honoured, test MCP elicitation the same three ways. If that also fails, record that the one-time-code fallback in the design applies.
- [ ] Write the findings file and commit it.

### Task 4: Spike — per-agent token usage

**Files:** Create `docs/spikes/usage-capture.md`.

- [ ] Register `SubagentStart` and `SubagentStop` hooks that log their payloads. Run a session that launches two subagents.
- [ ] From `agent_transcript_path`, extract per-message usage. Record the JSONL schema: field names for input, cache read, cache creation and output tokens, how repeated message IDs appear, and how wall-clock time can be derived.
- [ ] Record where the main session's own usage is found.
- [ ] If transcripts lack usage, enable `CLAUDE_CODE_ENABLE_TELEMETRY=1` with a local file exporter and record the `api_request` event fields.
- [ ] Write the findings file and commit it.

---

## Part B: Ledger core

### Task 5: Package layout, CI, and a hash-chained event log

**Files:**
- Create: `server/pyproject.toml`, `server/arf/__init__.py`, `server/arf/ledger/{__init__,interface,guards,filestore}.py` (moved from `ledger/`), `server/tests/ledger/test_ledger.py` (moved), `server/tests/ledger/test_chain.py`, `.github/workflows/ci.yml`
- Delete: `ledger/`
- Modify: `.gitignore` (add `spikes/`)

**Interfaces — produces:**
- `arf.ledger.filestore.ChainError(Exception)`
- `arf.ledger.filestore.verify_chain(events: list[dict]) -> None`
- Every event has `prev`: the SHA-256 hex of the previous event's `json.dumps(event, sort_keys=True)`, and `""` for the first.
- `FileLedger.replay` calls `verify_chain` first. `FileLedger._read_events` raises `ChainError` naming the 1-based line for a line that is not valid JSON.

- [ ] `pyproject.toml`: project `arf-ledger`, `requires-python = ">=3.11"`, package `arf`, dev dependency `pytest`, `testpaths = ["tests"]`.
- [ ] Move the package and tests; change imports to `arf.ledger`. Run `uv run --project server pytest -q`. Expected: 11 passed.
- [ ] Write failing tests in `test_chain.py`:
  - `test_events_are_chained`: after three operations, `events[1]["prev"]` equals the hash of `events[0]`, and `events[0]["prev"] == ""`.
  - `test_edited_event_fails_replay`: change one event's `data` in an export; `FileLedger(tmp).replay(events)` raises `ChainError`.
  - `test_removed_event_fails_replay`: drop a middle event; raises `ChainError`.
  - `test_truncated_last_line_is_reported`: append `{"seq": 9, "op": "cre` to `events.jsonl`; `FileLedger(root)` raises `ChainError` matching `line \d+`.
- [ ] Implement. Append with a single `write` call followed by `flush` and `os.fsync`.
- [ ] Update `test_tampered_export_fails_replay` to expect `ChainError`, and add `test_guards_still_checked_on_replay`: a chain rebuilt after removing the CheckRun raises `GuardError`.
- [ ] `ci.yml`: on push and pull request, `ubuntu-latest`, `astral-sh/setup-uv`, `uv run --project server pytest -q`.
- [ ] Run the suite. Expected: all pass. Commit.

### Task 6: Pack manifests

**Files:**
- Create: `server/arf/pack.py`, `server/tests/test_pack.py`, `server/tests/fixtures/toy-pack/{pack.toml,SPEC.md,checker.py,fixtures/T01/{case.toml,candidate.txt,expected.json}}`, `packs/covering-designs/baseline/starting/{smoke-5-3-2.txt,smoke-7-3-2.txt}`
- Modify: `packs/covering-designs/pack.toml`

**Toy pack.** The claim is a text file holding one integer. `checker.py --beat N --floor F --candidate PATH` prints one JSON object and exits: 0 `{"verdict":"better","score":n}` when `F <= n < N`; 1 `{"verdict":"valid","score":n}` when `n >= N`; 2 `{"verdict":"wrong","counterexample":...}` when the file holds a negative integer; 3 `{"verdict":"malformed"}` when it is not an integer; 4 `{"verdict":"alarm"}` when `n < F`. Its manifest maps these to `accepted`, `unmet`, `rejected_with_counterexample`, `malformed`, `alarm`. Two tiers: `smoke` with instances `i1` (`beat = 10`, `floor = 3`) and `i2` (`beat = "5 ; rm"`, used only by the argv test), and `review` with `[review] required = 2`.

**Manifest schema.** Required tables and keys:
- `[pack]` `name`, `version`, `spec`
- `[target]` `version` (int), `statement`, `claim_format`
- Built-in placeholders in any command: `{candidate}`, `{checker}` (the checker file), `{pack}` (the pack directory) and, for `reproduce`, `{trace}`. Any other `{name}` must be an instance parameter.
- `[checker]` `command` (list of strings with placeholders), `sha256` (string, may be empty), `path` (file the hash covers), optional `score_field`
- `[checker.exit_codes]` string keys to verdicts from the core set
- `[self_test]` `fixtures`
- `[tiers.<name>]` with `instances`: array of tables, each `id`, `params` (table), optional `starting` (path)
- `[review]` `required` (int, default 0), optional `reproduce` (argv list with `{candidate}` and `{trace}`)
- `[score]` `per_instance`, `aggregate` (`"sum"`, `"min"` or `"max"`), `better` (`"lower"` or `"higher"`)
- `[access]` `agents_read`, `agents_run`, `withheld`
- Optional `[inputs]`, `[heldout]`, `[baseline]`

**Interfaces — produces:**
- `PackError(Exception)` with `.problems: list[str]`
- `Instance(id: str, params: dict[str, Any], starting: Path | None)`
- `Pack` with attributes `root: Path`, `name`, `version`, `target_version: int`, `statement`, `checker_path: Path`, `checker_sha256: str`, `required_reviews: int`, `better: str`, `aggregate: str`, and methods `instances(tier: str) -> list[Instance]`, `instance(instance_id: str) -> Instance`, `check_argv(instance_id: str, candidate: Path) -> list[str]`, `verdict_for(exit_code: int) -> str` (unmapped gives `"error"`), `reproduce_argv(candidate: Path, trace: Path) -> list[str] | None`, `content_hash() -> str` (SHA-256 over `pack.toml` and the spec file).
- `load_pack(root: Path) -> Pack`, raising `PackError` listing every problem found.
- Console script `arf-pack-validate PACK_DIR...`: prints problems, exits 1 if any.

- [ ] Write failing tests:
  - `test_toy_pack_loads`: name, target version, two instances in `smoke`, `required_reviews == 0`.
  - `test_check_argv_fills_placeholders`: for `i1` ends with `["--beat", "10", "--floor", "3", "--candidate", str(path)]`.
  - `test_param_with_metacharacters_is_one_argument`: for `i2`, `"5 ; rm"` is a single element.
  - `test_unmapped_exit_code_is_error`: `verdict_for(9) == "error"`.
  - `test_all_problems_reported`: a manifest missing `[target]` and with an unknown verdict raises `PackError` with two problems.
  - `test_unknown_placeholder_is_a_problem`.
  - `test_covering_designs_conforms`: `load_pack("packs/covering-designs")` succeeds, `smoke` has instances `c-5-3-2` and `c-7-3-2`, and `verdict_for(1) == "unmet"`.
  - `test_event_totals_does_not_conform_yet`: raises `PackError`.
- [ ] Implement `pack.py`.
- [ ] Rewrite `packs/covering-designs/pack.toml` to the schema. Checker command: `["{checker}", "--cell", "{cell}", "--record", "{size_to_beat}", "--lower", "{lower}", "--design", "{candidate}"]`, where `{checker}` resolves to `checker_path`. Smoke instances: `c-5-3-2` (`cell = "5,3,2"`, `size_to_beat = 5`, `lower = 4`) and `c-7-3-2` (`cell = "7,3,2"`, `size_to_beat = 9`, `lower = 7`). Keep the existing baseline, inputs and tier information for calibration, benchmark and stretch with empty instance lists.
- [ ] Starting designs in the format of the pack spec, B.2. `smoke-5-3-2.txt`: header `5 3 2`, blocks `1 2 3`, `1 4 5`, `2 4 5`, `3 4 5`, `2 3 4`. `smoke-7-3-2.txt`: header `7 3 2`, blocks `1 2 3`, `1 4 5`, `1 6 7`, `2 4 6`, `2 5 7`, `3 4 7`, `3 5 6`, `1 2 4`, `3 5 7`.
- [ ] Run the tests. Expected: pass. Commit.

### Task 7: Checker self-test

**Files:**
- Create: `server/arf/selftest.py`, `server/tests/test_selftest.py`
- Delete: `tools/run_fixtures.py`
- Modify: `README.md`, `packs/covering-designs/SPEC.md` (B.6), `packs/event-totals/SPEC.md` (A.6): replace the fixture-runner command with `uv run --project server arf-selftest PACK_DIR -- COMMAND`

**Interfaces — produces:**
- `CaseResult(name: str, passed: bool, detail: str, exit_code: int | None, output: dict | None)`
- `run_fixtures(fixtures_dir: Path, command: list[str], timeout: float = 60.0, only: set[str] | None = None) -> list[CaseResult]`, with the comparison rules of the existing runner: expected exit code, and every key in `expected.json` present and equal.
- Console script `arf-selftest`, same arguments and exit statuses as the script it replaces.

- [ ] Failing tests against the toy checker: `test_passing_fixture`, `test_wrong_exit_code_fails_with_detail`, `test_missing_key_fails`, `test_timeout_is_a_failure` (a command that sleeps, `timeout=0.2`), `test_non_json_output_is_a_failure`.
- [ ] Implement by moving the logic. Run the tests. Expected: pass.
- [ ] Update the three documents. Commit.

### Task 8: Verifier

**Files:** Create `server/arf/verifier.py`, `server/tests/test_verifier.py`.

**Interfaces — consumes:** `Pack` from Task 6.

**Interfaces — produces:**
- `CheckerTampered(Exception)`
- `CheckOutcome(verdict: str, exit_code: int | None, score: float | None, output: bytes, command: list[str], environment_digest: str, duration_s: float)`
- `run_check(pack: Pack, instance_id: str, candidate: bytes, frozen_sha256: str, timeout: float = 600.0) -> CheckOutcome`
- `environment_digest(pack: Pack, frozen_sha256: str) -> str`: SHA-256 over `platform.platform()`, `sys.version`, `pack.content_hash()` and the checker hash.

Behaviour: hash `pack.checker_path` and raise `CheckerTampered` if it differs from `frozen_sha256`. Write the candidate bytes to a fresh temporary directory and run `pack.check_argv(...)` there with `cwd` set to it and a minimal environment (`PATH` only). Map the exit code with `pack.verdict_for`. Parse standard output as JSON to read `score_field`; if it does not parse, the verdict is `error`. A timeout gives verdict `error` and `exit_code=None`. `output` is the complete standard output followed by standard error.

- [ ] Failing tests:
  - `test_accepted_with_score`: candidate `b"7"` on `i1` gives `accepted`, `score == 7`.
  - `test_unmet`: `b"12"` gives `unmet`.
  - `test_counterexample`: `b"-1"` gives `rejected_with_counterexample`.
  - `test_tampered_checker_refused`: wrong `frozen_sha256` raises `CheckerTampered`.
  - `test_hanging_checker_is_error`: a pack copy whose checker sleeps, `timeout=0.3`, gives `error`.
  - `test_non_json_output_is_error_and_kept`: output bytes are returned in full.
  - `test_unmapped_exit_code_is_error`.
  - `test_empty_and_binary_candidates`: `b""` and `b"\xff\xfe"` give `malformed` with no exception.
  - `test_candidate_dir_is_clean`: the checker's working directory holds only the candidate file.
- [ ] Implement. Run the tests. Expected: pass. Commit.

### Task 9: Entity model, roles and the attempt workflow

**Files:** Modify `server/arf/ledger/{interface,guards,filestore}.py`, `server/tests/ledger/test_ledger.py`. Create `server/tests/ledger/test_workflow.py`.

**Interfaces — produces (in `interface.py`):**
- `ROLES`, `VERDICTS`, `MODES` tuples with the values in Global Constraints.
- `KINDS` adds `Checker`, `CheckerDraft`, `Message`, `Usage`.
- `REQUIRED_FIELDS`:
  - `Run`: `scoring_target_id`, `scoring_target_version`, `baseline_rev`, `fixture_rev`, `required_reviews`, `pack`, `pack_hash`, `tier`, `mode`
  - `Target`: `pack`, `version`, `role`, `statement`, `baseline_rev`
  - `Attempt`: `run_id`, `target_id`, `target_version`, `instance`, `route`, `claim`
  - `CheckRun`: `attempt_id`, `attempt_revision`, `candidate_sha256`, `target_version`, `checker_hash`, `baseline_rev`, `fixture_rev`, `command`, `exit_code`, `verdict`, `scope`, `environment_digest`
  - `CheckerDraft`: `target_id`, `sha256`, `command`
  - `Checker`: `pack`, `target_id`, `target_version`, `sha256`, `command`, `authors`
  - `Defect`: `attempt_id`, `attempt_revision`, `root_cause`, `stage_caught`, `minimal_trace`
  - `Message`: `run_id`, `sender`, `recipient`, `content_sha256`
  - `Usage`: `run_id`, `agent_id`, `role`, `tokens`
  - `Artifact`, `Review`: unchanged
- `TARGET_STATES = ("proposed", "specified", "checker_frozen", "active", "retired")`
- Every stored record carries `created_by: {"id", "role"}`.

**Rules (in `filestore.py` and `guards.py`):**
- Create permissions: `Run` by `human_owner`; `Target` by `human_owner` or `coordinator`, starting in `proposed`; `CheckRun`, `Message`, `Usage`, `Checker` by `service`; `Review` by the `referee` it names; `CheckerDraft` by `checker_author`; `Defect` by `referee` or `service`.
- A `Defect` created by a referee is stored with `reproduced = False` whatever the caller passes. `mark_reproduced(defect_id: str, actor: Actor) -> None` is `service` only.
- `freeze_checker(target_id: str, draft_id: str, actor: Actor) -> str` returns the Checker ID. Guards: `human_owner`; the target has no frozen checker; for a `scoring` target, no `candidate` Artifact exists for any attempt on that target ID and version; for a `branch` target, no author of any CheckerDraft for the target is the author of any revision of any attempt. It creates the `Checker` with `authors` set to the authors of every draft for the target, sets `checker_hash` and moves the target to `checker_frozen`.
- `set_target_state(target_id, state, actor)`: `specified` by `coordinator` or `human_owner`; `active` and `retired` by `human_owner`; only forward moves.
- Transitions:
  - `open → candidate`: unchanged.
  - `candidate → in_review`: `coordinator` with referees assigned, or `service` when the run's `required_reviews == 0`.
  - `in_review → open`: `service`, with a CheckRun for the current revision and candidate digest whose verdict is not `accepted`, or a reproduced Defect for the current revision.
  - `in_review → refuted`: `coordinator`, with a reproduced Defect for the current revision.
  - `in_review → verified`: the binding rule. The passing CheckRun must have `created_by.role == "service"` and verdict `accepted`. No author of any revision appears in the target's Checker `authors`.
  - `open → known`, `open → closed`: `coordinator` or the attempt's current author, with the existing evidence.
  - `open → expired`: `service`.
  - `verified → accepted`: `human_owner`.
- Remove `verifiers`, `verifier_id`, the `scheduler` role and the signature hook.

- [ ] Rewrite the existing tests' fixtures to the new fields and roles; they fail.
- [ ] Add failing tests in `test_workflow.py`:
  - `test_unmet_checkrun_cannot_verify`
  - `test_worker_cannot_create_checkrun`, `test_coordinator_cannot_create_checkrun`
  - `test_service_reopens_after_unmet`: `in_review → open` by `service` succeeds; by `worker` raises `GuardError`.
  - `test_zero_review_path`: `service` moves `candidate → in_review` when `required_reviews == 0`, and is refused when it is 2.
  - `test_refute_needs_coordinator_and_reproduced_defect`
  - `test_referee_cannot_mark_defect_reproduced`: stored `reproduced` is `False`.
  - `test_worker_cannot_file_defect`
  - `test_freeze_refused_when_candidate_exists`
  - `test_branch_freeze_refused_when_draft_author_authored_attempt`
  - `test_freeze_twice_refused`
  - `test_draft_only_by_checker_author`
  - `test_checker_author_cannot_verify_own_attempt`: binding rule, author clause.
  - `test_revision_by_second_worker_records_author`
  - `test_target_states_move_forward_only`
- [ ] Implement. Run the whole suite. Expected: pass. Commit.

### Task 10: Service — runs, attempts and workers

**Files:** Create `server/arf/service.py`, `server/tests/service/conftest.py`, `server/tests/service/test_runs_and_workers.py`.

**Interfaces — consumes:** `FileLedger`, `Actor`, `GuardError` (Task 9); `load_pack` (Task 6).

**Interfaces — produces:**
- `SERVICE = Actor("ledger-service", "service")`
- `LedgerService(ledger, packs_root: Path)`. Every public method takes `actor: Actor` first and raises `GuardError` when the role is not the one named below.
- `human_owner`:
  - `start_run(actor, pack: str, tier: str, mode: str, budget: dict | None = None) -> dict` returns `{"run_id", "target_id", "checker_frozen": bool}`. It loads the pack, reuses the pack's scoring Target for the manifest's target version or creates it, and records `pack_hash`.
  - `set_mode(actor, run_id: str, mode: str) -> None`: refused when the run has `mode_locked`. The Run keeps `mode_history`.
- `coordinator`:
  - `run_state(actor, run_id: str) -> dict`: `{"run", "mode", "budget", "targets": [...], "attempts": [{"id", "instance", "route", "state", "revision"}], "best": {instance_id: {"attempt_id", "score"}}}`
  - `query(actor, kind: str, fields: list[str], **filters) -> list[dict]`: each row holds `id` and the requested fields only.
  - `open_attempt(actor, run_id: str, instance: str, route: str, brief: str, target_id: str | None = None) -> str`
  - `close_attempt(actor, attempt_id: str, to: str, evidence: dict) -> str`, where `to` is `closed`, `known` or `refuted`.
- `worker`:
  - `my_brief(actor, attempt_id: str) -> dict`: claims the attempt for `actor.id` on first call and returns `{"attempt_id", "instance", "params", "starting", "route", "brief", "claim", "revision"}`. A second agent's call raises `GuardError`. A revision assignment made with `assign_revision` lets a new agent claim.
  - `submit_candidate(actor, attempt_id: str, data: bytes, claim: str, replay_command: str, notes: str = "") -> dict`: one call stores the bytes, revises the attempt when it already has a candidate, creates the `candidate` Artifact, and moves `open → candidate`. Returns `{"revision", "sha256"}`.
  - `close_route(actor, attempt_id: str, blocker: str, artifact: bytes | None = None) -> str`
- `coordinator`: `assign_revision(actor, attempt_id: str) -> None` releases the claim on an `open` attempt.
- `service` internals: `log_message(run_id, sender: str, recipient: str, content: bytes) -> str` (content stored as an artifact, hash in the Message); `record_usage(run_id, agent_id: str, role: str, tokens: dict, wall_clock_s: float, attempt_id: str | None = None) -> str`.
- `coordinator` or `human_owner`: `usage(actor, run_id: str) -> dict`: token totals by type per role, and wall-clock per role.

- [ ] `conftest.py`: a `svc` fixture with a `FileLedger` in `tmp_path`, `packs_root` pointing at the test fixtures, and actors `OWNER`, `COORD`, `W1`, `W2`, `R1`, `R2`, `CA1`, `CA2`.
- [ ] Failing tests:
  - `test_start_run_records_pack_and_mode`
  - `test_start_run_only_by_owner`
  - `test_start_run_reuses_frozen_target`: a second run on the same pack returns the same `target_id`.
  - `test_set_mode_logged_and_lock_respected`
  - `test_open_attempt_unknown_instance_refused`
  - `test_first_worker_claims_second_refused`
  - `test_worker_cannot_touch_unclaimed_attempt`: `submit_candidate` by `W2` on `W1`'s attempt raises `GuardError`.
  - `test_submit_candidate_is_one_call`: afterwards the state is `candidate`, the artifact exists and the ledger gained exactly the expected events.
  - `test_empty_and_binary_candidate_stored_exactly`: stored bytes equal the input for `b""` and `b"\xff\xfe"`.
  - `test_resubmit_creates_revision_two`
  - `test_long_fields_stored_in_full`: a 200,000-character `claim` reads back unchanged.
  - `test_query_returns_only_requested_fields`
  - `test_usage_totals_by_role`
  - `test_message_logged_with_hash`
- [ ] Implement. Run the suite. Expected: pass. Commit.

### Task 11: Service — checks, verification and acceptance

**Files:** Modify `server/arf/service.py`. Create `server/tests/service/test_checks.py`.

**Interfaces — consumes:** `run_check`, `CheckerTampered` (Task 8).

**Interfaces — produces:**
- `worker`: `self_check(actor, attempt_id: str, data: bytes) -> dict`: runs the frozen checker and returns `{"verdict", "score", "summary", "output_sha256"}`. Creates no CheckRun.
- `coordinator`: `request_check(actor, attempt_id: str) -> dict`: returns `{"verdict", "score", "state", "checkrun_id", "summary", "output_sha256"}`.
- `human_owner`: `accept_result(actor, attempt_id: str) -> str`
- any role that may read the attempt: `open_output(actor, sha256: str) -> bytes`
- `"summary"` is the parsed checker JSON when it parses and the full text otherwise. A counterexample is never shortened.

`request_check` sequence: refuse unless the attempt is `candidate` or `in_review` and its target has a frozen checker; when the run requires no reviews and the state is `candidate`, move to `in_review` as `SERVICE`; run the checker on the stored candidate bytes; store the output as an artifact; create the CheckRun as `SERVICE` with `scope` taken from the pack's target statement and instance; on `rejected_with_counterexample` create a Defect as `SERVICE` and mark it reproduced; on any verdict other than `accepted` move `in_review → open` and release the claim; on `accepted`, attempt `in_review → verified` as `SERVICE` and leave the attempt `in_review` if required reviews are still missing. `CheckerTampered` propagates as `GuardError` and records nothing.

- [ ] Failing tests:
  - `test_check_accepted_verifies_with_zero_reviews`: state `verified`, and `run_state` shows the score under `best`.
  - `test_check_unmet_reopens`
  - `test_counterexample_creates_reproduced_defect`
  - `test_check_refused_without_frozen_checker`
  - `test_tampered_checker_records_nothing`
  - `test_self_check_creates_no_checkrun`
  - `test_revision_two_needs_its_own_check`: after an `unmet` check, a resubmission and no new check, the state is not `verified`.
  - `test_accept_only_by_owner`
  - `test_best_score_respects_direction`: with `better = "lower"`, the lower of two verified scores is kept.
  - `test_full_output_retrievable`
- [ ] Implement. Run the suite. Expected: pass. Commit.

### Task 12: Service — reviews and defects

**Files:** Modify `server/arf/service.py`. Create `server/tests/service/test_reviews.py`.

**Interfaces — produces:**
- `coordinator`: `assign_review(actor, attempt_id: str, checks: list[str]) -> list[str]`: one review slot per assigned check, returning slot IDs, and moves `candidate → in_review`.
- `referee`:
  - `my_assignment(actor, attempt_id: str) -> dict`: claims one free slot for `actor.id` and returns `{"attempt_id", "revision", "candidate_sha256", "assigned_check", "claim", "instance", "params"}`. It never returns other reviews, defects or referee identities.
  - `submit_review(actor, attempt_id: str, result: str, evidence: bytes | None = None) -> str`, where `result` is `pass` or `fail`.
  - `file_defect(actor, attempt_id: str, root_cause: str, minimal_trace: bytes, stage: str = "review") -> dict`: returns `{"defect_id", "reproduced": bool}`. When the pack declares `[review] reproduce`, the service runs it with the candidate and the trace in a clean directory, and a non-zero exit marks the Defect reproduced. Without it, the Defect stays unreproduced.
- `query` for the `referee` role is refused for `Review` and `Defect`.

- [ ] Add `reproduce = ["python3", "{pack}/reproduce.py", "{candidate}", "{trace}"]` to the toy pack's `review` tier variant, with a `reproduce.py` that exits 1 when the trace file's integer equals the candidate's.
- [ ] Failing tests:
  - `test_two_referees_claim_two_slots_third_refused`
  - `test_referee_sees_no_peer_verdict`: after `R1` submits, `R2`'s `my_assignment` and any `query` reveal nothing of it.
  - `test_review_bound_to_current_revision`: a review of revision 1 does not count after revision 2.
  - `test_verified_needs_required_reviews_and_check`
  - `test_defect_reproduced_by_service`: a matching trace gives `reproduced: True`, and the coordinator can then refute.
  - `test_defect_not_reproduced_stays_open`
  - `test_no_reproduce_command_means_unreproduced`
  - `test_worker_cannot_file_defect_on_own_attempt`
- [ ] Implement. Run the suite. Expected: pass. Commit.

### Task 13: Service — checker authoring, freezing and branch targets

**Files:** Modify `server/arf/service.py`. Create `server/arf/crosscheck.py`, `server/tests/service/test_checkers.py`.

**Interfaces — produces:**
- `checker_author`:
  - `target_spec(actor, target_id: str) -> dict`: `{"target_id", "statement", "claim_format", "spec_path", "fixtures_path", "exit_codes"}`. It is the only read this role has.
  - `submit_checker(actor, target_id: str, data: bytes, command: list[str]) -> dict`: stores the draft and returns `{"draft_id", "sha256", "self_test": {"passed": int, "failed": [names]}}` from `run_fixtures`.
- `arf.crosscheck.Disagreement(case: str, a: dict, b: dict)`
- `arf.crosscheck.cross_check(pack: Pack, draft_a: Path, draft_b: Path, extra_cases: list[Path] = ()) -> list[Disagreement]`: runs both drafts on every fixture case and every extra case directory, and reports cases where exit code or compared output keys differ.
- `coordinator`:
  - `compare_checkers(actor, target_id: str) -> dict`: `{"drafts": [{"draft_id", "author", "self_test"}], "disagreements": [...]}`
  - `open_branch_target(actor, run_id: str, statement: str, relation: str, reason: str) -> str`, where `relation` is one of `special_case`, `weaker_claim`, `generalization`, `related_question`.
- `human_owner`:
  - `freeze_checker(actor, target_id: str, draft_id: str) -> dict`: refused when the draft fails its self-test or the target has fewer than two drafts by distinct authors. It writes the checker to `pack.checker_path` for a scoring target and to the artifact store for a branch target, records the hash, and returns `{"checker_id", "sha256"}`.
  - `approve_branch(actor, target_id: str) -> None`: sets `approved_by` and moves the target to `active`.

- [ ] Failing tests, using two copies of the toy checker and one deliberately wrong copy:
  - `test_checker_author_reads_only_target_spec`: `query`, `run_state` and `my_brief` raise `GuardError`.
  - `test_submit_runs_self_test`
  - `test_cross_check_reports_disagreement`: the wrong copy differs on a named case.
  - `test_cross_check_agreeing_drafts_empty`
  - `test_freeze_needs_two_authors`
  - `test_freeze_refused_when_self_test_fails`
  - `test_freeze_only_by_owner`
  - `test_freeze_refused_after_candidate_exists`
  - `test_branch_target_lineage_recorded`
  - `test_branch_attempt_stops_at_candidate_until_frozen`: `request_check` on a branch attempt raises `GuardError` naming the missing checker.
  - `test_branch_result_needs_owner_approval`
- [ ] Implement. Run the suite. Expected: pass. Commit.

### Task 14: Conformance, server layer

**Files:** Create `server/tests/conformance/test_rules.py`, `server/tests/conformance/test_end_to_end.py`.

Each test in `test_rules.py` drives `LedgerService` only, and asserts both the refusal and that the ledger gained no state from it:

- [ ] `test_role_cannot_call_another_roles_method`: parametrised over every public method and every role not entitled to it.
- [ ] `test_revision_two_cannot_use_revision_one_pass`
- [ ] `test_each_binding_clause`: parametrised over stale candidate digest, wrong checker hash, wrong baseline revision, wrong fixture revision, CheckRun not created by `service`, checker author among attempt authors.
- [ ] `test_freeze_by_attempt_author_refused`, `test_freeze_twice_refused`
- [ ] `test_worker_cannot_file_defect_on_own_attempt`, `test_referee_cannot_mark_reproduced`
- [ ] `test_check_with_altered_checker_bytes_refused`
- [ ] `test_unmet_cannot_promote`
- [ ] `test_tampered_export_fails_replay`
- [ ] `test_end_to_end.py::test_toy_run_replays`: two checker authors, cross-check, freeze, a run with two workers of which one reaches `accepted` and one `unmet` then revised by a second worker to `accepted`, owner acceptance; then `FileLedger(new_root).replay(export)` yields equal `query` results for every kind.
- [ ] `test_end_to_end.py::test_review_run_replays`: the same on the `review` tier with two referees and one reproduced defect.
- [ ] Run the whole suite. Expected: pass. Commit.

### Task 15: Documents

**Files:** Modify `README.md`, `docs/BRIEF.md` (links to `ledger/`), `docs/ledger-cyoda.md` (file references).

- [ ] README layout block and Getting started: `server/` replaces `ledger/` and `tools/`; commands are `uv run --project server pytest -q`, `arf-selftest` and `arf-pack-validate`.
- [ ] Point the brief's and the Cyoda note's links at `server/arf/ledger/`.
- [ ] `grep -rn "ledger/\|tools/run_fixtures" README.md docs packs` returns only paths that exist.
- [ ] Commit.
