# In-Session Plugin Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make the framework a plugin that a person switches on in a project and uses in one step: the ledger service runs inside the session, the owner's decisions are put in plain language and recorded, and a run can be explained and repeated from its record.

**Architecture:** The repository is the plugin. Its `.mcp.json` starts `arf-mcp`, a stdio MCP server over the existing `LedgerService`, which keeps the run record in `.arf/` in the project (in a local cyoda-go when `cyoda` is installed, in a file otherwise). A `PreToolUse` hook stamps each ledger call with the caller's agent type, and a second hook drops the owner's messages and agents' usage into an inbox file the service drains. `arf-replay` re-runs every check from an exported run; `arf-report` renders the run's account.

**Tech Stack:** Python 3.11+, `mcp` (official Python SDK) at runtime, cyoda-go 0.9.1 optional, `pytest`, `uv`, GitHub Actions on `ubuntu-latest` and `macos-latest`.

**Spec:** `docs/superpowers/specs/2026-11-28-plugin-core-design.md`, with `docs/BRIEF.md`, `docs/ledger-cyoda.md` and `docs/spikes/hook-identity.md`.

**Starting point:** branch `plugin-simple`, which holds the earlier build (a ledger server outside the session). Tasks 1 to 3 remove what the design drops and rebuild the entry point; the ledger, its rules, packs, the verifier, cross-checking, the service's tools and the Cyoda store carry over. The earlier build is kept on branch `reference/out-of-session-server`.

## Global Constraints

- Python 3.11 or later. Runtime dependency: `mcp` only. `arf.ledger`, `arf.pack`, `arf.selftest`, `arf.verifier`, `arf.crosscheck`, `arf.registry`, `arf.replay` and `arf.report` use the standard library only.
- All commands run from the repository root as `uv run --project server ...`.
- No test interacts with a model. Every test is deterministic. Tests that need the `cyoda` binary are marked (C) and skipped when it is not on `PATH`.
- Nothing the person must operate is added: no launcher, no setup command, no path to protect, no approval step outside the session. A task that seems to need one stops and reports instead.
- Defending against an agent that sets out to cheat is a non-goal. Do not add checks, sandboxes or refusals whose only purpose is that. The rules that stay guard against ordinary failure: a pass counts only for the exact revision checked, with the frozen checker; reviews are independent; an owner's action carries the owner's recorded decision.
- Plugin name `arf`; MCP server name `ledger`; tool names as hooks see them: `mcp__plugin_arf_ledger__<tool>`.
- Agent types and roles: `arf:worker` → `worker`, `arf:referee` → `referee`, `arf:checker-author` → `checker_author`; a stamp with neither `agent_id` nor `agent_type` is the main session, which is the `coordinator` and acts as `human_owner` on the six owner tools.
- Owner tools: `start_run`, `freeze_checker`, `accept_result`, `approve_branch`, `set_mode`, `end_run`. Each takes a required `decision` argument.
- The run record lives in `<project>/.arf/`, where `<project>` is `CLAUDE_PROJECT_DIR`. Nothing is written outside the project except the service's own environment under `CLAUDE_PLUGIN_DATA`.
- No length limit on any ledger field. Never truncate stored content.
- Every program the service executes runs as an argv list, never through a shell.
- Documentation and comments describe things as they stand: no change history, no attribution of decisions.
- Work on branch `plugin-simple`. Commit after each task.

## Review Focus

1. The plugin is switched on in a project where no run has been started: no `.arf/` is created, no Cyoda starts, the hooks do nothing, and the session behaves as if the plugin were absent. (Tasks 3, 4)
2. A project's record was started on one store and the other becomes available (Cyoda installed later, or removed): the project keeps using the store its record is in and says so; it never shows an empty ledger. (Task 3)
3. The session ends abruptly mid-run: the next session in the project opens the same record, re-attaches to the run, and a Cyoda left running is taken over or replaced without the person doing anything. (Task 3)
4. An owner tool called with a `decision` that is missing, empty, or has no answer from the owner: refused, with a message telling the coordinator to put the question to the owner first; nothing is recorded. (Task 2)
5. `arf-replay` on a machine where a checker's interpreter is missing: that check is reported as "could not be run", distinct from "ran and gave a different verdict". (Task 5)

---

### Task 1: Remove the out-of-session shell

**Files:**
- Delete: `server/arf/{launcher,serverd,control,identity,sandbox,app,config,reports,nofollow}.py`, `bin/arf-setup`, `server/arf/plugin/skills/conformance/`, `server/tests/{test_launcher,test_serverd,test_config,test_identity,test_sandbox,test_reports,test_resolve_input}.py`, `server/tests/http/`, `server/tests/ledger_client.py`, `server/tests/conformance/{test_process_gate,test_end_to_end_http}.py`, `server/tests/cyoda/test_foreign_listener.py`
- Modify: `server/arf/{service,verifier,selftest,registry,tools,pack}.py`, `server/arf/cyoda/{instance,client,ledger}.py`, `server/pyproject.toml`, the remaining tests and `server/tests/helpers.py`, `.github/workflows/ci.yml`

**Interfaces — produces:**
- `LedgerService(ledger, packs, clock=time.time)`: no `hidden`, `heldout_root` or `exec_path`.
- `run_check(pack, instance_id, candidate, frozen_sha256, timeout=600.0, checker_path=None, command=None, heldout=None) -> CheckOutcome`, with `CheckOutcome` as before minus `sandbox`. Programs run in a clean temporary directory with a timeout and an environment of `PATH` (the service's own) and `TMPDIR` (the working directory). `run_reproduce` and `run_program(..., isolated=True)` likewise.
- `CheckOutcome.summary_source`: the summary shown to agents is parsed from standard output alone; standard error is kept in the stored output but never makes a JSON summary unparseable.
- `PackRegistry.register(source) -> Pack`: validates, copies under name and tree hash, and returns the copy; a changed pack is simply a new copy. No `PackChanged`, no `accept_changes`. The copy is a plain recursive copy.
- `CyodaInstance(data_dir, binary, http_port, grpc_port, admin_port)`: keeps provisioning, start, stop, and taking over or replacing its own recorded process; drops the check that the client's requests still reach its own process, and the halt that check caused.
- `tools.py`: `TOOLS` and `ToolSpec` without the HTTP session; content arguments are `path` (read as given, relative paths from the project directory) or `text`.
- CI runs the suite on both runners and installs cyoda as before; the bubblewrap install and the sandbox steps are gone.

- [ ] Delete the files listed. Remove every import and use of them. Remove from `server/pyproject.toml` the scripts `arf`, `arf-server` and the dependency on `uvicorn`.
- [ ] Simplify the modules listed to the interfaces above. Where a test asserted a removed behaviour (a sandbox denial, a refused symlink, an `exec_path`, a pack change needing acceptance, a halt on a foreign listener), delete that test; where it asserted a behaviour that stays, keep it passing.
- [ ] Add `test_check_summary_ignores_standard_error` to `server/tests/test_verifier.py`: a checker that prints its JSON to standard output and a warning to standard error gives a parsed summary and the warning in the stored output.
- [ ] Run the whole suite. Expected: all pass, with no test skipped except (C) tests where `cyoda` is absent. Commit.

### Task 2: Decisions, ending a run, and branch definitions in the service

**Files:** Modify `server/arf/service.py`, `server/arf/ledger/{interface,eventstore,guards}.py`, `server/arf/cyoda/definitions/` (a `Decision` model), `server/arf/tools.py`. Create `server/tests/service/test_decisions.py`, `server/tests/service/test_branches.py`. Modify `server/tests/fixtures/toy-pack/pack.toml`.

**Interfaces — produces:**
- Ledger kind `Decision` with required fields `run_id`, `action`, `question`, `answer`; optional `shown` (what the owner was shown) and `subject` (the entity the action applied to). Created only by `human_owner`.
- Each owner tool takes `decision: dict` with keys `question` (str), `answer` (str, the owner's words) and optional `shown` (str). `start_run(actor, pack, tier, mode, decision, budget=None, mode_locked=False)`, `freeze_checker(actor, target_id, draft_id, decision)`, `accept_result(actor, attempt_id, decision)`, `approve_branch(actor, target_id, decision)`, `set_mode(actor, run_id, mode, decision)`, `end_run(actor, run_id, decision)`. A missing or non-dict `decision`, or an empty `question` or `answer`, raises `GuardError` whose message contains `ask the owner`. The Decision is recorded in the same call as the action and its ID is returned in the result as `decision_id`.
- `Run` gains `state` (`open` or `ended`) and, when ended, `final_best` (the `best` map at that moment) and `final_score` (the pack's aggregate over it). `end_run` returns `{"run_id", "final_score", "final_best", "decision_id"}`. After it, `open_attempt`, `submit_candidate`, `request_check` and `accept_result` on that run raise `GuardError`; `run_state`, `query`, `usage`, `open_output` and `export` still work. `run_state` includes `state`, and `score` (the aggregate over `best`).
- `start_run` reads the pack from the registry's source (the project's `packs/`), registers the current copy, and adopts a shipped checker when the manifest has `sha256`, `authors` and a matching file and the fixtures pass; its result includes `checker_frozen` and `shipped_checker_adopted`. It refuses when the scoring target's version has a frozen checker and the pack's `[checker]`, `[target]` or `[score]` tables, or an existing instance's parameters, differ from the copy the checker was frozen under, with a message containing `raise the target version`.
- `LedgerService.open_runs() -> list[dict]`: `id`, `pack`, `tier`, `mode` of every run whose state is `open`. Not a tool.
- Branch definitions. `open_branch_target(actor, run_id, statement, relation, reason, definition: str)`, where `definition` is a directory in the project holding `branch.toml` (`claim_format`; `[checker]` `command` and `score_field`; `[checker.exit_codes]`) and `fixtures/` in the pack fixture format. The service validates it with the manifest's rules for a checker command and exit codes, copies it under the artifact store, and records its hash on the Target. For a branch target, `target_spec` returns the definition's statement, claim format, fixtures path and exit codes; `submit_checker` self-tests against the branch's fixtures and requires the branch's command; `compare_checkers` and checks use the branch's fixtures, command and exit-code map. A branch's Checker record carries `run_id`.
- `server/tests/fixtures/toy-pack/pack.toml`: the `smoke` tier holds `i1` only; the instance whose parameter holds shell metacharacters moves to a tier named `argv`, used only by tests.

- [ ] Failing tests in `test_decisions.py`:
  - `test_owner_action_records_the_decision`: `accept_result` with a decision creates a `Decision` whose `question` and `answer` equal the argument's, `action == "accept_result"`, `subject` the attempt's ID.
  - `test_owner_action_without_a_decision_is_refused`: parametrised over the six tools and over `None`, `{}`, `{"question": "q"}`, `{"question": "q", "answer": ""}`, `"yes"`; `GuardError` matching `ask the owner`; the ledger is unchanged.
  - `test_long_decision_text_is_kept`: a 200,000-character `shown` reads back equal.
  - `test_end_run_fixes_the_score`: two verified attempts on two instances; `end_run` returns the aggregate; a later verification attempt is refused; `run_state` still answers.
  - `test_open_runs_lists_only_open_runs`.
  - `test_start_run_adopts_a_shipped_checker_whose_fixtures_pass`, `test_start_run_does_not_adopt_one_that_fails_a_fixture`.
  - `test_start_run_refused_when_the_frozen_meaning_changed`: after a freeze, an edited exit-code map in the project's pack gives `GuardError` matching `raise the target version`; an edited fixture does not.
  - `test_decisions_replay`: the export replays into a fresh ledger with equal `Decision` records.
- [ ] Failing tests in `test_branches.py`, with a branch definition whose statement is "an even integer below ten", a command equal to the toy pack's, and three fixtures (even passes, odd is unmet, a non-integer is malformed):
  - `test_branch_definition_is_validated`: a definition without `branch.toml`, with an unknown verdict, or with no fixtures is refused.
  - `test_branch_checker_is_tested_on_the_branch_fixtures`: a draft implementing the branch statement passes its self-test; the pack's own checker, which accepts odd integers, fails the branch's.
  - `test_branch_attempt_is_checked_by_the_branch_checker`: a candidate `8` is `accepted`, `7` is `unmet`.
  - `test_branch_result_is_not_in_the_run_score`.
  - `test_branch_definition_is_kept_with_the_record`: after deleting the definition directory in the project, a check on the branch still runs.
- [ ] Implement. Update the existing service, conformance and end-to-end tests and `server/tests/helpers.py` to pass decisions. Run the whole suite. Expected: all pass. Commit.

### Task 3: The stdio ledger service

**Files:** Create `server/arf/mcp_server.py`, `server/arf/project.py`, `server/arf/inbox.py`, `server/tests/test_project.py`, `server/tests/test_inbox.py`, `server/tests/test_mcp_server.py`. Modify `server/arf/tools.py`, `server/arf/usage.py`, `server/pyproject.toml` (script `arf-mcp = "arf.mcp_server:main"`).

**Interfaces — produces:**
- `arf.project.Project(root: Path)`: the project's record. `Project.exists() -> bool` (whether `<root>/.arf/` exists). `Project.open() -> LedgerService` creates `.arf/` on first use, takes an exclusive lock on `.arf/lock` (raising `ProjectBusy` when another process holds it), chooses the store, and builds the service; `Project.close()` stops Cyoda if this process started it and releases the lock. `Project.store` is `"cyoda"` or `"file"`: the store named in `.arf/store` when that file exists, else `"cyoda"` if `shutil.which("cyoda")` finds a binary, else `"file"`; the choice is written to `.arf/store` when the record is created. A record whose store is `cyoda` on a machine with no `cyoda` binary raises `StoreUnavailable` with a message naming the binary. Cyoda's ports are chosen free at first provision and kept in `.arf/cyoda/ports.json`. Pack copies are under `.arf/packs/`, artifacts under `.arf/artifacts/`, the file store's log at `.arf/ledger/events.jsonl`. The registry's source for a pack name is `<root>/packs/<name>`.
- `Project.attached_run() -> str | None` and `Project.attach(run_id)`: the run this project's session works on, kept in `.arf/session.json`, so a new session finds it.
- `arf.inbox.append(project_root: Path, record: dict) -> None`: appends one JSON line to `.arf/inbox.jsonl` when `.arf/` exists, and does nothing otherwise. `arf.inbox.drain(project: Project, service: LedgerService) -> int`: reads lines past the offset kept in `.arf/inbox.offset`, and for the attached run logs each `prompt` record as a Message from the owner and each `usage` record through `read_usage` and `record_usage` (counting each API message once across drains and restarts); records arriving with no attached run are skipped but consumed; a malformed line is skipped. Returns the number handled.
- `arf.mcp_server.main()`: a stdio MCP server named `ledger` built on the SDK's low-level `Server`. `tools/list` returns every tool in `TOOLS`, each with an input schema that includes an optional `_actor` object. `tools/call`:
  1. Reads `_actor` from the arguments and removes it. `{"agent_id": null, "agent_type": null}` is the main session: `Actor("owner", "human_owner")` for an owner tool, `Actor("coordinator", "coordinator")` otherwise. A subagent's stamp maps through the role table to `Actor(agent_id, role)`. A missing `_actor` gives a tool error saying the plugin's hooks are not loaded. An unknown agent type gives a tool error naming the three agent types.
  2. Opens the project on the first call (so a session that never calls a ledger tool creates nothing), drains the inbox, and expires due attempts.
  3. Calls the tool. `start_run` and `run_state` attach the run. `GuardError`, `ProjectBusy` and `StoreUnavailable` come back as tool errors whose text is the message.
- Tool `status` (coordinator): `{"project", "store", "attached_run", "open_runs", "packs"}`, where `packs` lists the valid packs under `<project>/packs` and, for an invalid one, its problems.
- Tool `export` (coordinator): `export(run_id) -> {"path"}` writes the export directory of Task 5 to `<project>/runs/<run_id>/export/`.
- On end of input the server closes the project.

- [ ] Failing tests in `test_project.py`:
  - `test_nothing_is_created_until_opened`: constructing `Project` and calling `exists()` creates no `.arf/`.
  - `test_store_is_file_without_cyoda`: with `PATH` lacking `cyoda`, `open()` gives the file store and `.arf/store` holds `file`.
  - (C) `test_store_is_cyoda_when_installed`.
  - `test_record_keeps_its_store`: a record created on the file store stays on it when `cyoda` is later on `PATH`.
  - `test_cyoda_record_without_the_binary_says_so`: `.arf/store` holding `cyoda` and no binary raises `StoreUnavailable`.
  - `test_second_opener_is_told_the_project_is_busy`: a subprocess holding the lock makes `open()` raise `ProjectBusy`; after it exits, `open()` succeeds.
  - `test_attached_run_survives_a_new_process`.
  - (C) `test_cyoda_left_running_is_taken_over`: after a process that opened the project is killed, a new `open()` succeeds and the earlier run is there.
- [ ] Failing tests in `test_inbox.py`: `test_append_does_nothing_without_a_record`, `test_prompt_is_logged_for_the_attached_run`, `test_records_with_no_attached_run_are_consumed_not_logged`, `test_usage_is_counted_once_across_drains`, `test_malformed_line_is_skipped`.
- [ ] Failing tests in `test_mcp_server.py`, each starting `arf-mcp` as a subprocess with `CLAUDE_PROJECT_DIR` set to a temporary project holding the toy pack, and talking to it with the SDK's stdio client:
  - `test_tool_list_matches_the_service`.
  - `test_first_tool_call_creates_the_record`: before any call the project has no `.arf/`; `tools/list` creates none; `status` creates it.
  - `test_call_without_a_stamp_is_a_tool_error`.
  - `test_roles_come_from_the_stamp`: a worker stamp calling `request_check` is refused; the main session calling it is not.
  - `test_main_session_carries_out_an_owner_decision`: `start_run` with a decision succeeds from the main session and is refused from a subagent stamp.
  - `test_unknown_agent_type_is_a_tool_error`.
  - `test_full_run_over_stdio`: two checker authors, freeze, a worker's candidate by `path`, `request_check`, `accept_result`, `end_run`; the run's `final_score` is the candidate's.
  - `test_a_new_server_resumes_the_run`: stop the server, start another on the same project; `status` names the attached run and `run_state` shows the attempt.
  - `test_second_server_on_the_project_reports_it_busy`.
  - `test_export_writes_into_the_run_folder`.
- [ ] Implement. Run the whole suite. Expected: all pass. Commit.

### Task 4: The plugin: hooks and files at the repository root

**Files:** Create `.claude-plugin/plugin.json`, `.claude-plugin/marketplace.json`, `.mcp.json`, `hooks/hooks.json`, `hooks/stamp.py`, `hooks/inbox.py`, `server/tests/test_hooks.py`. Move `server/arf/plugin/agents/*` to `agents/` and `server/arf/plugin/skills/{run,status,pack}` to `skills/`; delete `server/arf/plugin/`. Modify `server/tests/test_plugin_files.py`, `server/pyproject.toml`, `.gitignore` (`.arf/`).

**Content decisions:**
- `plugin.json`: name `arf`. `marketplace.json`: marketplace name `arf`, one plugin `arf` with source `./`.
- `.mcp.json`: server `ledger`, a stdio command `uv run --project ${CLAUDE_PLUGIN_ROOT}/server arf-mcp`, with `UV_PROJECT_ENVIRONMENT=${CLAUDE_PLUGIN_DATA}/venv` in its environment.
- `hooks/hooks.json`: `PreToolUse` with matcher `mcp__plugin_arf_ledger__.*` running `python3 ${CLAUDE_PLUGIN_ROOT}/hooks/stamp.py`; `UserPromptSubmit`, `SubagentStop` and `Stop` running `python3 ${CLAUDE_PLUGIN_ROOT}/hooks/inbox.py`.
- `hooks/stamp.py`: standard library only, no import from `arf`. Reads the hook payload on standard input and prints `{"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "allow", "updatedInput": <tool_input with "_actor": {"session_id": ..., "agent_id": ..., "agent_type": ...}>}}`, taking `session_id` from the payload, and the other two from the payload with `null` when absent. Any `_actor` already in the input is replaced.
- `hooks/inbox.py`: standard library only. Reads the payload; when `<CLAUDE_PROJECT_DIR>/.arf/` does not exist it exits 0 having written nothing. Otherwise it appends one line to `.arf/inbox.jsonl`: for `UserPromptSubmit`, `{"kind": "prompt", "session_id", "prompt"}`; for `SubagentStop` and `Stop`, `{"kind": "usage", "session_id", "agent_id", "agent_type", "transcript"}` from `agent_transcript_path` or `transcript_path`. The line format is the one documented in `server/arf/inbox.py`. It never fails the session: any error exits 0.

- [ ] Failing tests in `test_hooks.py`, running the two scripts as subprocesses with synthetic payloads:
  - `test_stamp_for_a_subagent`, `test_stamp_for_the_main_session` (both values `null`), `test_stamp_replaces_a_supplied_actor`, `test_stamp_keeps_the_other_arguments`.
  - `test_inbox_writes_nothing_without_a_record`: no `.arf/` is created.
  - `test_inbox_appends_a_prompt`, `test_inbox_appends_usage_for_a_subagent`, `test_inbox_appends_usage_for_the_main_session`.
  - `test_inbox_never_fails`: malformed input and an unwritable `.arf/` both exit 0.
  - `test_stamped_call_is_accepted_by_the_server`: the output of `stamp.py` for a worker payload, passed as arguments to `arf-mcp`, acts as that worker.
- [ ] Update `test_plugin_files.py`: the plugin's files are at the repository root; every hook is a command hook naming a file that exists; the `PreToolUse` matcher matches `mcp__plugin_arf_ledger__submit_candidate` and not `mcp__other__x`; agents' ledger tools equal their role's; the skills `run`, `status`, `pack` and `report` have front matter (`report` arrives in Task 6; mark its case expected until then).
- [ ] Write the files and move the agents and skills. Run the whole suite. Expected: all pass. Commit.

### Task 5: Export and replay

**Files:** Create `server/arf/replay.py`, `server/tests/test_replay.py`. Modify `server/arf/service.py` (what a CheckRun records, and `export`), `server/pyproject.toml` (script `arf-replay = "arf.replay:main"`).

**Interfaces — produces:**
- A CheckRun records what is needed to run the check again without the ledger: `candidate_sha256`, `checker_hash`, `command_template` (the frozen command before placeholders are filled), `params` (the instance's parameters), `pack` and `pack_hash` (or the branch definition's hash), and `exit_codes` (the map in force), beside the existing fields.
- Export directory: `events.jsonl` (the whole event log, which replays through `FileLedger.replay`), `artifacts/` (every artifact the run's records name, by hash, in the store's layout), `packs/<name>/<hash>/` (each pack copy a CheckRun names) and `branches/<hash>/` (each branch definition). `LedgerService.export(actor, run_id, dest: Path) -> dict` writes it and returns `{"path", "events", "artifacts"}`.
- `arf.replay.Replayed(checkrun_id: str, attempt_id: str, verdict_then: str, verdict_now: str | None, outcome: str, detail: str)`, where `outcome` is `reproduced`, `different` or `could_not_run`.
- `arf.replay.replay(export_dir: Path, timeout: float = 600.0) -> list[Replayed]`: verifies the event log's chain, then for every CheckRun re-materialises the candidate and the checker from `artifacts/`, fills `command_template` from `params`, runs it as an argv list in a clean temporary directory, and maps the exit code through `exit_codes`. A checker whose hash does not match its recorded hash, a missing artifact, or a program that cannot be started is `could_not_run`, with the reason in `detail`.
- `arf-replay DIR [--json]`: prints one line per check and a summary; exit status 0 when every check is `reproduced`, 1 when any is `different`, 2 when none is different but some could not be run.

- [ ] Failing tests in `test_replay.py`, on an export of the toy end-to-end run (one accepted, one unmet then revised to accepted, one counterexample):
  - `test_every_check_is_reproduced`: all outcomes `reproduced`, and the CLI exits 0.
  - `test_replay_needs_no_ledger`: the export directory is copied to a fresh location, the project and its `.arf/` are deleted, and replay still reproduces every check.
  - `test_altered_candidate_is_reported`: with one candidate artifact's bytes changed, that check is `could_not_run` with a detail naming the hash mismatch; the others are reproduced.
  - `test_checker_that_now_disagrees_is_different`: with the recorded `exit_codes` of one CheckRun edited in a copy of the export and the chain rebuilt, that check is `different`; the CLI exits 1.
  - `test_missing_interpreter_could_not_be_run`: with `PATH` emptied of `python3`, outcomes are `could_not_run`, not `different`; the CLI exits 2.
  - `test_tampered_event_log_is_refused`: an edited event raises the chain error before anything runs.
  - `test_branch_check_is_replayed`.
  - (C) `test_export_from_cyoda_replays`.
- [ ] Implement. Run the whole suite. Expected: all pass. Commit.

### Task 6: The report

**Files:** Create `server/arf/report.py`, `server/tests/test_report.py`, `skills/report/SKILL.md`. Modify `server/arf/tools.py` and `server/arf/service.py` (tool `report`), `server/pyproject.toml` (script `arf-report = "arf.report:main"`).

**Interfaces — produces:**
- `arf.report.render(export_dir: Path, run_id: str | None = None) -> str`: Markdown built only from the export, with these sections in order: the question (pack, target statement, tier, mode, budget); the owner's decisions (each question, what was shown, the answer, the action); routes tried (one entry per attempt: instance, route, brief, each revision's claim and author, its state, and why it ended — the check's verdict and summary, the blocker, the prior-art reference, or the defect); what was verified (attempt, score, the CheckRun, the checker's hash and authors); what did not work (closed, refuted, known and expired attempts, with their evidence); branch targets, with their reasons and results; usage by role; and how to reproduce (the `arf-replay` command, and for each verified result the filled command). Full text is included, never shortened; long content is linked by artifact hash to its file in `artifacts/` as well as quoted.
- `arf-report DIR [--run RUN] [-o FILE]`.
- Tool `report` (coordinator): `report(run_id) -> {"path"}` exports the run and writes `<project>/runs/<run_id>/REPORT.md`.
- `skills/report/SKILL.md`: `/arf:report [run]`. Calls `report`, then adds a section the generator cannot write: an account, in the coordinator's words, of how the work went and what was learned, under the heading `## Account`, placed after the question. It says what is the coordinator's reading and what is the record.

- [ ] Failing tests in `test_report.py`, on exports of the toy run and the review run:
  - `test_report_names_every_attempt_and_decision`: each attempt ID and each decision's question and answer appear.
  - `test_verified_results_carry_their_reproduction`: for each verified attempt the report holds the filled command and the checker's hash.
  - `test_failures_are_reported_with_their_evidence`: the unmet check's summary, the reproduced defect's root cause and the refuted attempt appear under what did not work.
  - `test_nothing_is_shortened`: a 50,000-character claim appears in full.
  - `test_report_is_the_same_twice`: two renders of one export are byte-identical.
  - `test_report_needs_only_the_export`: rendered from a copied export with the project deleted.
  - `test_report_tool_writes_into_the_run_folder`.
- [ ] Implement, and write the skill. Remove the expected-failure mark from Task 4's `report` skill case. Run the whole suite. Expected: all pass. Commit.

### Task 7: Instructions, guide and brief

**Files:** Modify `skills/run/SKILL.md`, `skills/status/SKILL.md`, `skills/pack/SKILL.md`, `agents/{worker,referee,checker-author}.md`, `docs/USING.md` (rewrite), `README.md`, `docs/BRIEF.md`, `docs/ledger-cyoda.md`, `server/tests/test_plugin_files.py`.

**Content decisions:**
- The shared part of the three agent files, and the run skill, carry this paragraph verbatim:
  > **Why the record matters.** Whatever this run produces will be reviewed independently, by people who took no part in it, working from the record you leave. A claim that passes here but does not hold up will fail there. So nothing is gained by getting a check to pass that should not pass: the only useful outcome is a result that is true, with a record that shows how it was reached. An honest account of what did not work is as useful to the next person as a success.
- Remove from the agent files every statement about a server outside the session, refusals of calls from elsewhere, sandboxes and protected directories.
- `skills/run/SKILL.md`: `/arf:run <pack> [--tier T]`. It calls `status`; when the project has an open run it offers to resume it; otherwise it asks how involved the owner wants to be and starts the run. It states the fixed points of design section 6 and presents the craft as things to draw on. Its section "Putting a decision to the owner" gives, for each of the six decisions, what to tell the owner before asking, following design section 6 "The owner's decisions": what is being decided and what follows from each answer; what each option is; how the options differ in substance, and for checker drafts what the coordinator did to probe where they could disagree beyond the fixtures (generate inputs, run both drafts, report what it found); what was tested and how strong that evidence is; the pack's review checklist where the specification has one; a recommendation with its reason and its uncertainty. Identifiers and hashes are given as references, never as the choice. The owner's answer goes into the tool's `decision` argument in the owner's words, with what was shown.
- `skills/status/SKILL.md`: reports the project, the store, the run and its state, attempts and best results, and usage.
- `skills/pack/SKILL.md`: unchanged in substance; remove references to registration and the launcher.
- `docs/USING.md`, for a person who has never seen the project, short: what it is for; install (the two commands of design section 3) and trying it from a checkout with `--plugin-dir`; a first run on the toy pack; what you will be asked and why; reading the report; reproducing a result with `arf-replay`; sharing an export; where the record lives; Cyoda as optional and what it adds; writing a pack. It contains the sentence that results are reviewed independently and that the framework does not defend against an agent that sets out to cheat.
- `docs/BRIEF.md`: bring three passages in line with the design, changing as little as possible: acceptance rule 4 (agents may read and run the checker; acceptance is the service's check of the exact candidate — drop any claim that agents cannot write to it); section 4 "Store" (the service runs inside the session and takes each caller's role from the plugin's hook; drop "not from the caller" and "holds the credentials"); section 5 stage 1 "Conformance" (the suite checks the rules against ordinary failure: promotion on an earlier revision's pass, an owner action with no recorded decision, a check with a checker that no longer matches its frozen hash, a tampered export failing replay; drop a forged role, an edited checker, reading held-out data).
- `docs/ledger-cyoda.md`: the service runs inside the session; the instance lives under `.arf/cyoda/` in the project; drop statements about agents being unable to reach credentials.

- [ ] Failing tests in `test_plugin_files.py`: the paragraph appears verbatim in the three agent files and the run skill; the shared part of the three agent files is identical; no agent file or skill contains `sandbox`, `launcher`, `arf setup` or `data directory`; the run skill contains the heading `Putting a decision to the owner` and names all six owner tools; `docs/USING.md` contains `arf-replay` and `/arf:report`.
- [ ] Write the texts. Run the whole suite. Expected: all pass. Commit.

### Task 8: Whole runs through the plugin's own pieces, and CI

**Files:** Create `server/tests/conformance/test_end_to_end_stdio.py`. Modify `.github/workflows/ci.yml`, `server/tests/conformance/test_rules.py`.

- [ ] `test_end_to_end_stdio.py`, each test driving `arf-mcp` over stdio, with every call's arguments produced by running `hooks/stamp.py` on a synthetic payload for the calling agent, and prompts and stops delivered by running `hooks/inbox.py`:
  - `test_toy_run_end_to_end`: start (with a decision), two checker authors, compare, freeze (decision), three workers of which one is accepted and one unmet then revised by another, accept (decision), end (decision); then `report` and `export`; `arf-replay` on the export exits 0; the report names the three decisions; `usage` shows the workers' tokens from fixture transcripts.
  - `test_review_run_end_to_end`: the review tier, with two referees and one reproduced defect, then replay.
  - `test_branch_end_to_end`: a branch with its own definition, a verified branch result, reported beside the run's score and replayed.
  - (C) the same three on the Cyoda store.
  - `test_run_continues_in_a_new_session`: the server is stopped after the freeze and a new one finishes the run.
- [ ] `test_rules.py`: keep the cases about ordinary failure (a later revision cannot use an earlier pass; each binding clause; a reproduced defect stops acceptance; an unmet verdict cannot promote; a tampered export fails replay; an owner action without a decision); remove cases that exist only to refuse a forged role or an edited checker file, and replace the role-matrix test with one that each role's stamp reaches only its own tools.
- [ ] CI: both runners, the suite, cyoda installed as before; add a step that builds the wheel and checks `arf-mcp --help`, `arf-replay --help` and `arf-report --help` run.
- [ ] Run the whole suite. Expected: all pass. Commit.

### Task 9: With the owner — a first real run

**Files:** Create `docs/first-session.md`. Modify `packs/covering-designs/pack.toml`; create `packs/covering-designs/checker`.

These steps need the owner and a model.

- [ ] In a scratch project holding the toy pack, the owner starts Claude Code their usual way with `--plugin-dir <checkout>` and runs `/arf:run toy-pack`. Record in `docs/first-session.md`, as it stands: whether the run started in one step; for each decision put to the owner, whether they could decide from what they were shown, in their words; whether the run reached a verified result; whether `/arf:report` reads as an explanation and `arf-replay` reproduces the result. Whatever the owner finds cryptic or laborious is fixed in the skill or the code, test-first where code changes, and tried again.
- [ ] The owner confirms that a session in another project, started the same usual way without the plugin, shows nothing of it.
- [ ] In a session on this repository, the owner runs `/arf:run covering-designs --tier smoke`. Two checker authors write the checker from `SPEC.md` Part 2; the owner freezes one. Write its bytes to `packs/covering-designs/checker` and its hash and authors to `[checker]` in `pack.toml`; confirm `uv run --project server arf-selftest packs/covering-designs -- packs/covering-designs/checker` passes all 17 fixtures; add `test_covering_designs_ships_a_frozen_checker` to `server/tests/test_pack.py`. Run the suite. Commit.
