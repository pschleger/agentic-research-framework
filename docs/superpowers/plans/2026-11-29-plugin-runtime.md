# Plugin Runtime Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Turn the ledger service core into something a person can run: a ledger server outside the session with process-based identity, an execution sandbox, registered pack copies, the ledger held in Cyoda, a launcher and setup, and a plugin (hooks, agents, skills) that only launched sessions load.

**Architecture:** The installed `arf` launcher starts `arf-server` (HTTP on localhost, plus a Unix control socket in the data directory, with a local Cyoda as its child), registers the project's packs, starts the owner's session command with the installed plugin loaded through `--plugin-dir`, and registers its process. The server accepts MCP calls and hook reports only from the session process, takes each caller's role from Claude Code's own `PreToolUse` report joined to the call by its tool-use ID, and passes an `Actor` to the existing `LedgerService`. Checks run from the server's own copies of packs and checkers, inside an execution sandbox.

**Tech Stack:** Python 3.11+, `mcp` (official Python SDK) and `uvicorn` at runtime, cyoda-go 0.9.1 on SQLite, `httpx` and `pytest` for tests, `uv`, GitHub Actions on `ubuntu-latest` and `macos-latest`.

**Spec:** `docs/superpowers/specs/2026-11-28-plugin-core-design.md`, with `docs/ledger-cyoda.md` and the findings in `docs/spikes/`.

**Order:** Tasks 1 to 10 build and test everything on the file ledger. Tasks 11 to 13 add the Cyoda store behind the same `Ledger` interface and make it the store real runs use. Task 14 needs the owner.

## Global Constraints

- Python 3.11 or later. Runtime dependencies: `mcp` and `uvicorn` only. `arf.ledger`, `arf.pack`, `arf.selftest`, `arf.verifier` and `arf.crosscheck` stay standard-library only.
- All commands run from the repository root as `uv run --project server ...`.
- No test interacts with a model. Every test is deterministic.
- Tests never touch the real data directory: every test uses a temporary one. The control socket's path must stay under 100 characters, so tests create the data directory with `tempfile.mkdtemp(dir="/tmp")`.
- The plugin is never enabled in Claude Code's settings. Its files live in the package at `server/arf/plugin/` and reach a session only through the launcher's `--plugin-dir`.
- Tests that need the `cyoda` binary are marked (C) and are skipped when it is not on `PATH`. CI installs cyoda `v0.9.1` with `CYODA_COSIGN_VERIFY=required`, so they run there. Cyoda ports: HTTP `47616`, gRPC `47617`, admin `47618`; tests use free ports.
- Plugin name: `arf`. MCP server name in the plugin: `ledger`. Tool names as hooks see them: `mcp__plugin_arf_ledger__<tool>`.
- Default port `47615`, on `127.0.0.1` only. Default data directory `~/.local/share/arf`, overridden by `ARF_DATA_DIR`, created with mode `0700`.
- Agent types and roles: `arf:worker` → `worker`, `arf:referee` → `referee`, `arf:checker-author` → `checker_author`. A report with neither `agent_id` nor `agent_type` is the main session. Anything else is refused.
- Owner tools: `start_run`, `freeze_checker`, `accept_result`, `approve_branch`, `set_mode`. Each tool definition carries `_meta` `{"anthropic/requiresUserInteraction": true}`.
- No shared secret anywhere, and no field in a tool's input that says who is calling.
- No length limit on any ledger field. Never truncate stored content.
- Every program the server executes runs as an argv list, never through a shell.
- Documentation and comments describe things as they stand: no change history, no attribution of decisions.
- Work on branch `plugin-runtime`. Commit after each task.

## Review Focus

1. A tool call whose hook report never arrives: the call waits at most 2 seconds, is refused, and records nothing. (Task 5)
2. The server restarts while a session is running: the session's registration is restored and its next call succeeds. (Task 7)
3. A registered session exits and its process ID is reused by another process: that process is refused. (Task 4)
4. A candidate path outside the session's project, or a symlink that resolves into the data directory: refused, and nothing is stored. (Task 6)
5. The server is itself started inside a sandbox, so it cannot create one: checks still run, each CheckRun records sandbox `none`, and start-up says so. (Task 2)

---

### Task 1: Pack and checker copies

The server checks from its own copies. Nothing a check executes is read from the project.

**Files:**
- Create: `server/arf/registry.py`, `server/tests/test_registry.py`
- Modify: `server/arf/pack.py`, `server/arf/service.py`, `server/tests/helpers.py`, `server/tests/conftest.py`, and the service and conformance tests that edit pack files

**Interfaces — produces:**
- `arf.pack.tree_hash(root: Path) -> str`: SHA-256 over every file's relative POSIX path and bytes, sorted by path. `Pack.tree_hash()` calls it.
- `arf.registry.PackChanged(Exception)` with `.changes: list[str]` (lines such as `modified: pack.toml`, `added: fixtures/T06/case.toml`, `removed: reproduce.py`).
- `arf.registry.PackRegistry(data_dir: Path)`:
  - `register(source: Path, accept_changes: bool = False) -> Pack`: validates with `load_pack`, copies the tree to `<data_dir>/packs/<name>/<tree_hash>/`, records `source` and the current hash in `<data_dir>/packs/<name>/current.json`, and returns the copy. A name already registered with a different hash raises `PackChanged` unless `accept_changes`.
  - `current(name: str) -> Pack`, `at(name: str, tree_hash: str) -> Pack`, `source(name: str) -> Path`, `names() -> list[str]`. Unknown names raise `KeyError`.
- `arf.registry.DirectoryPacks(root: Path)`: the same four read methods over a plain directory of packs, where `at` returns the pack as it is on disk. Used by tests that do not need copies.
- `LedgerService(ledger, packs)`, where `packs` is a `PackRegistry` or `DirectoryPacks`. `LedgerService.pack(name)` returns `packs.current(name)`.
- `Run.pack_hash` is the tree hash. Every check, self-check and reproduction uses `packs.at(run["pack"], run["pack_hash"])` and refuses with `GuardError` matching `pack copy` when that copy's tree hash no longer equals `run["pack_hash"]`.
- The frozen checker's bytes are always read from `ledger.artifact_path(checker["sha256"])`, for scoring and branch targets alike. `freeze_checker` writes no file into a pack.
- `my_brief` returns `starting` as a path under `packs.source(name)`; `target_spec` returns `spec_path` and `fixtures_path` under `packs.source(name)`.
- `LedgerService.adopt_shipped_checker(name: str) -> str | None`: when the registered pack's `[checker]` has a non-empty `sha256`, a list `authors`, and a checker file with that hash, and the pack's scoring target has no frozen checker, it creates the target if absent (as `Actor("owner", "human_owner")`), stores the bytes, creates one `CheckerDraft` per author (as `Actor(author, "checker_author")`), freezes the first, and returns the Checker ID. Otherwise `None`.
- Manifest: optional `[checker] authors` (list of strings). `load_pack` reports a problem when `sha256` is non-empty and `authors` is missing or empty.

- [ ] Failing tests in `test_registry.py`:
  - `test_register_copies_the_tree`: the copy holds every file of the source; `at(name, hash).root != source`.
  - `test_changed_pack_needs_acceptance`: after editing `SPEC.md` in the source, `register` raises `PackChanged` whose `changes == ["modified: SPEC.md"]`; with `accept_changes=True` it returns a pack with a new hash, and `at(name, old_hash)` still loads the old copy.
  - `test_invalid_pack_is_not_registered`: a source failing `load_pack` raises `PackError` and `names()` is unchanged.
  - `test_tree_hash_covers_every_file`: changing a fixture file changes `tree_hash`.
- [ ] Failing service tests (new file `server/tests/service/test_copies.py`), with `svc` built on a `PackRegistry`:
  - `test_project_edits_after_run_start_do_not_change_a_verdict`: after `start_run`, edit the source's `pack.toml` exit-code map; `request_check` on `b"12"` still returns `unmet`.
  - `test_check_refused_when_the_copy_is_altered`: editing the registered copy raises `GuardError` matching `pack copy`, and the ledger gains nothing.
  - `test_checker_runs_from_the_store`: after freezing, overwriting the source's checker file changes no verdict; overwriting the artifact file raises `GuardError` matching `frozen hash`.
  - `test_brief_points_at_the_project`: `my_brief(...)["starting"]` and `target_spec(...)["spec_path"]` start with the source path.
  - `test_shipped_checker_is_adopted`: a pack copy whose manifest records the toy checker's hash and `authors = ["a", "b"]` gives a frozen target with `authors == ["a", "b"]`; a second call returns `None`.
  - `test_shipped_checker_with_wrong_hash_is_ignored`.
- [ ] Implement. Change `conftest.py` so `svc` uses a `PackRegistry` over a temporary data directory with the fixture packs registered, and keep a `packs_root` fixture that is the registered source. Update `helpers.freeze_toy` to store the checker bytes in the artifact store.
- [ ] Rewrite the existing tests that tamper with pack files so that each alters what the server now trusts: the artifact file for checker tampering, the registered copy for manifest tampering. Tests that edit the pack before `frozen_run` re-register it with `accept_changes=True`.
- [ ] Run the whole suite. Expected: all pass. Commit.

### Task 2: Execution sandbox

**Files:**
- Create: `server/arf/sandbox.py`, `server/tests/test_sandbox.py`
- Modify: `server/arf/verifier.py`, `server/arf/selftest.py`, `server/arf/service.py`, `server/arf/pack.py`, `.github/workflows/ci.yml`

**Interfaces — produces:**
- `arf.sandbox.kind() -> str`: `"seatbelt"` when `sandbox-exec` can start a trivial profile, `"bubblewrap"` when `bwrap` can run a trivial command, else `"none"`. The result is probed once per process.
- `arf.sandbox.wrap(argv: list[str], workdir: Path, readable: list[Path], hidden: list[Path]) -> list[str]`: returns `argv` prefixed for the detected mechanism, or unchanged for `none`. The profile denies network access, allows writes only under `workdir`, denies reads under each `hidden` path except paths listed in `readable`, and allows reads elsewhere.
- `run_check(..., hidden: list[Path] = (), heldout: Path | None = None)` and `run_reproduce(..., hidden=...)` wrap their argv. `CheckOutcome` gains `sandbox: str`. `run_program(..., isolated=True, hidden=...)` wraps too.
- `LedgerService(ledger, packs, hidden: list[Path] = ())`: the paths passed to every execution as `hidden`. Each CheckRun records `sandbox`.
- Manifest placeholder `{heldout}` in a checker command: allowed only when the pack has a `[heldout]` table, and filled with `heldout`. `LedgerService.heldout_root: Path | None`; the held-out directory for a pack is `heldout_root / pack.name`.

- [ ] Failing tests in `test_sandbox.py`. Those marked (S) are skipped when `kind() == "none"`:
  - `test_kind_is_one_of_the_three`.
  - `test_wrap_is_identity_without_a_mechanism` (monkeypatch `kind`).
  - (S) `test_network_is_denied`: a program that opens a TCP connection to a listening local socket exits non-zero, and the listener sees no connection.
  - (S) `test_writes_outside_the_workdir_are_denied`: writing a file in a sibling temporary directory fails; writing in `workdir` succeeds.
  - (S) `test_hidden_directory_is_unreadable_but_given_files_are_readable`: reading `hidden/secret` fails; reading `hidden/given` listed in `readable` succeeds.
  - (S) `test_checker_cannot_read_the_ledger`: with the service's `hidden` set to its data directory, a frozen checker that tries to read `events.jsonl` gets verdict `error`, and the CheckRun records the mechanism's name.
  - `test_unsandboxed_check_still_runs_and_says_so`: with `kind` patched to `none`, `request_check` works and the CheckRun's `sandbox == "none"`.
  - `test_heldout_placeholder_needs_a_heldout_table`: `load_pack` reports a problem for `{heldout}` without `[heldout]`.
  - (S) `test_heldout_is_readable_only_by_the_checker`: a checker given `{heldout}` reads a file there; a draft's self-test cannot.
- [ ] Implement. For Seatbelt, generate the profile text per call and pass it with `sandbox-exec -p`. For bubblewrap, bind the filesystem read-only, bind `workdir` read-write, mount an empty tmpfs over each hidden path and re-bind the readable files, and unshare the network.
- [ ] CI: run the suite on `ubuntu-latest` and `macos-latest`. On Ubuntu, install `bubblewrap` first. Add a step on macOS that fails if `uv run --project server python -c "import arf.sandbox as s; assert s.kind() == 'seatbelt'"` fails, so the (S) tests are known to run somewhere.
- [ ] Run the suite. Expected: all pass, with (S) tests passing or skipped. Commit.

### Task 3: Timeboxes

**Files:** Modify `server/arf/service.py`. Create `server/tests/service/test_timebox.py`.

**Interfaces — produces:**
- `open_attempt(actor, run_id, instance, route, brief, target_id=None, timebox_minutes: float | None = None)`: stores `expires_at` (epoch seconds) on the Attempt. `my_brief` returns `timebox_minutes` and `expires_at`.
- `LedgerService(..., clock: Callable[[], float] = time.time)`.
- `LedgerService.expire_due() -> list[str]`: for every `open` attempt whose `expires_at` has passed, transition to `expired` as `SERVICE`; returns their IDs. Takes no actor and is not a tool.

- [ ] Failing tests, with an injected clock:
  - `test_open_attempt_past_its_timebox_expires`: state `expired`, and a later `submit_candidate` by the worker raises `GuardError`.
  - `test_attempt_within_its_timebox_is_left`.
  - `test_submitted_attempt_does_not_expire`: a `candidate` attempt past its time stays `candidate`.
  - `test_no_timebox_never_expires`.
  - `test_expiry_replays`: the export replays into a fresh ledger to the same state.
- [ ] Implement. Run the suite. Expected: all pass. Commit.

### Task 4: Session identity

**Files:** Create `server/arf/identity.py`, `server/tests/test_identity.py`.

**Interfaces — produces:**
- `ProcessInfo(pid: int, ppid: int, started: float, path: str)`.
- `process_info(pid: int) -> ProcessInfo | None` and `peer_pid(client_port: int, server_port: int) -> int | None`: the process owning the client end of an established localhost TCP connection to `server_port`. Implemented for macOS and Linux; the spike used `lsof -nP -iTCP:<port> -FpcR` and `proc_pidpath`.
- `Session(id: str, root_pid: int, root_started: float, project: Path, pid: int | None, pid_started: float | None, run_id: str | None)`.
- `SessionRegistry(state_path: Path, info: Callable[[int], ProcessInfo | None] = process_info)`:
  - `register(root_pid: int, project: Path) -> Session`: records the root with its start time; persisted to `state_path`.
  - `unregister(session_id: str) -> None`.
  - `session_for(pid: int) -> Session | None`: returns the session whose bound `pid` this is. When a registered session has no bound `pid` yet and `pid` is the root or descends from it, binds this `pid` (with its start time) and returns the session. A process whose start time differs from the recorded one is not the recorded process. Returns `None` for everything else.
  - `attach(session_id: str, run_id: str) -> None`.
  - Loading `state_path` drops sessions whose root is no longer the recorded process.

The session binds to the first process in the launched tree that contacts the server. That process is Claude Code itself: no agent runs before the session has connected to its MCP servers.

- [ ] Failing tests, using a fake `info` built from a dict for the tree cases:
  - `test_first_descendant_binds`: with tree `root → wrapper → claude`, `session_for(claude)` returns the session, and again on a second call.
  - `test_later_descendant_is_refused`: after `claude` binds, `session_for(shell_child_of_claude)` is `None`.
  - `test_second_claude_started_by_an_agent_is_refused`: a process deeper in the tree, bound session unchanged.
  - `test_process_outside_the_tree_is_refused`.
  - `test_reused_pid_is_refused`: after binding, the same `pid` with a different `started` returns `None`.
  - `test_registration_survives_reload`: a new `SessionRegistry` on the same `state_path` returns the session for the bound `pid`.
  - `test_dead_root_is_dropped_on_reload`.
  - `test_peer_pid_finds_this_process`: connect a real socket to a listening socket in the test and assert `peer_pid(client_port, server_port) == os.getpid()`.
  - `test_peer_pid_finds_a_child_process`: a `python -c` subprocess connects and holds the connection; `peer_pid` equals the subprocess's PID.
- [ ] Implement. Run the suite. Expected: all pass. Commit.

### Task 5: Hook reports and usage

**Files:** Create `server/arf/reports.py`, `server/arf/usage.py`, `server/tests/test_reports.py`, `server/tests/test_usage.py`, `server/tests/fixtures/transcripts/{main.jsonl,agent.jsonl}`.

**Interfaces — produces:**
- `arf.reports.Refused(Exception)`.
- `ROLE_OF_AGENT_TYPE = {"arf:worker": "worker", "arf:referee": "referee", "arf:checker-author": "checker_author"}`, `OWNER_TOOLS` as in Global Constraints, `TOOL_PREFIX = "mcp__plugin_arf_ledger__"`.
- `ReportStore(wait_s: float = 2.0, keep_s: float = 300.0, clock=time.monotonic)`:
  - `add(session_id: str, payload: dict) -> None`: stores a `PreToolUse` payload under `(session_id, payload["tool_use_id"])`. Entries older than `keep_s` are dropped.
  - `caller(session_id: str, tool_use_id: str, tool: str) -> Actor`: waits up to `wait_s` for the report, removes it, and returns the Actor. Raises `Refused` when no report arrives, when the report's `tool_name` is not `TOOL_PREFIX + tool`, when the agent type is not one the plugin defines, or when a subagent calls an owner tool. The main session calling an owner tool is `Actor("owner", "human_owner")`; calling any other tool it is `Actor(f"main:{session_id}", "coordinator")`; a subagent is `Actor(payload["agent_id"], ROLE_OF_AGENT_TYPE[payload["agent_type"]])`. A report is used once.
- `arf.usage.read_usage(transcript: Path, seen: set[str]) -> tuple[dict[str, int], float, set[str]]`: sums usage over `assistant` records once per `message.id` not in `seen`, returning tokens as `{"input", "cache_read", "cache_creation", "output"}`, the seconds between the first and last timestamp among the newly counted records, and the newly counted IDs.

- [ ] Fixture transcripts: small, hand-written files in the schema of `docs/spikes/usage-capture.md`, including one message written as two records with the same `message.id`, and records of other types.
- [ ] Failing tests:
  - `test_subagent_report_gives_its_role`: `agent_type` `arf:referee`, `agent_id` `a1` gives `Actor("a1", "referee")`.
  - `test_main_session_is_coordinator`, `test_main_session_on_an_owner_tool_is_the_owner`.
  - `test_subagent_cannot_call_an_owner_tool`.
  - `test_unknown_agent_type_is_refused`: parametrised over `worker`, `general-purpose`, `other:worker`, and `agent_id` without `agent_type`.
  - `test_missing_report_is_refused_after_the_wait`: with `wait_s=0.05`, raises `Refused` within a second.
  - `test_report_arriving_during_the_wait_is_used`: `add` from another thread after 20 ms.
  - `test_report_for_another_tool_is_refused`, `test_report_is_used_once`, `test_report_from_another_session_is_not_used`.
  - `test_usage_counts_each_message_once`: totals equal the fixture's hand-computed sums.
  - `test_usage_reports_only_the_delta`: a second call with the returned `seen` gives zero tokens; after appending a record it gives that record's usage.
  - `test_usage_ignores_malformed_lines`: a truncated last line is skipped.
- [ ] Implement. Run the suite. Expected: all pass. Commit.

### Task 6: MCP tools and the HTTP application

**Files:** Create `server/arf/tools.py`, `server/arf/app.py`, `server/tests/http/conftest.py`, `server/tests/http/test_tools.py`, `server/tests/http/test_gate.py`. Modify `server/pyproject.toml` (dependencies `mcp`, `uvicorn`; dev dependency `httpx`).

**Interfaces — consumes:** `LedgerService`, `ENTITLED` (core); `SessionRegistry`, `peer_pid` (Task 4); `ReportStore`, `read_usage` (Task 5).

**Interfaces — produces:**
- `arf.tools.TOOLS: dict[str, ToolSpec]`, one entry per key of `ENTITLED` plus `status`, where `ToolSpec(name, description, input_schema: dict, owner: bool, call: Callable[[LedgerService, Actor, dict, Session], Any])`. Descriptions are one sentence. `owner` is true exactly for `OWNER_TOOLS`.
- Bytes cross the boundary by path or as text. Tools that take bytes (`submit_candidate`, `self_check`, `close_route`, `submit_review`, `file_defect`, `submit_checker`) accept exactly one of `path` and `text`. `resolve_input(session: Session, args: dict, data_dir: Path) -> bytes`: a `path` is resolved with symlinks followed and must lie inside `session.project` and outside `data_dir`, else `GuardError`. `open_output` returns `{"text": ...}` when the bytes are UTF-8 and `{"base64": ...}` otherwise.
- `start_run` attaches the session to the new run; `run_state` attaches it to the run it names. `status` (coordinator) returns `{"session", "run", "sandbox", "packs"}`.
- `arf.app.build_app(service: LedgerService, sessions: SessionRegistry, reports: ReportStore, port: int, data_dir: Path) -> Starlette` with:
  - `POST /mcp`: MCP over streamable HTTP, stateless, JSON responses, built on the SDK's low-level `Server` so that tool definitions carry `_meta`. `tools/list` returns every tool. `tools/call` resolves the caller with `reports.caller(session.id, meta["claudecode/toolUseId"], name)` and calls the tool. A `GuardError` or `Refused` is returned as a tool error whose text is the message; nothing else is caught.
  - `POST /hook`: accepts Claude Code hook payloads. `PreToolUse` goes to `reports.add`. `UserPromptSubmit` is logged with `service.log_message(run, "owner", "main-session", prompt bytes)`. `SubagentStop` and `Stop` read the transcript at `agent_transcript_path` or `transcript_path` with `read_usage` and call `service.record_usage`, with the role from `agent_type`, `coordinator` for `Stop`, and the attempt the agent holds a claim or slot on. Message and usage reports for a session attached to no run are dropped. Always answers `200` with `{}`.
  - `GET /health`: `{"ok": true}`, for any caller.
  - Every request to `/mcp` and `/hook` is first matched to a session with `sessions.session_for(peer_pid(...))`. No session: `403`, and the request is not processed.

- [ ] `http/conftest.py`: a `server` fixture that runs the app with `uvicorn` in a thread on a free port, over a `LedgerService` on a temporary data directory with the toy pack registered and `os.getpid()` registered as a session root with `project` set to a temporary directory; and a `client` helper `call(tool, args, agent=None, report=True)` that posts the `PreToolUse` report (unless `report=False`) and then the `tools/call` request with a fresh tool-use ID, returning the parsed result or raising on a tool error. `agent` is `None` for the main session or `(agent_id, agent_type)`.
- [ ] Failing tests in `test_tools.py`:
  - `test_tool_list_matches_the_service`: names equal `set(ENTITLED) | {"status"}`; exactly the owner tools carry `_meta["anthropic/requiresUserInteraction"] is True`.
  - `test_every_tool_has_a_schema_and_a_short_description`: each description is one sentence of at most 200 characters.
  - `test_full_run_over_http`: `start_run` (main session), two checker authors `submit_checker` by `path`, `compare_checkers`, `freeze_checker`, `open_attempt`, worker `my_brief` and `submit_candidate` by `path`, `request_check`, `accept_result`; the attempt is `accepted`.
  - `test_candidate_as_text`, `test_binary_candidate_by_path_is_stored_exactly` (`b"\xff\xfe"`), `test_both_path_and_text_is_refused`.
  - `test_open_output_text_and_base64`.
  - `test_start_run_attaches_the_session`, `test_run_state_attaches_an_existing_run`.
  - `test_guard_error_is_a_tool_error_with_the_message`.
  - `test_long_text_round_trips`: a 200,000-character claim.
- [ ] Failing tests in `test_gate.py`:
  - `test_call_from_another_process_is_refused`: a `python -c` subprocess posts a well-formed report and call; both get `403`, and the ledger is unchanged.
  - `test_forged_report_from_another_process_does_not_authorise_a_call`: the subprocess posts a report naming `arf:referee`; a call from the test process with that tool-use ID and `report=False` is refused.
  - `test_call_without_a_report_is_refused`.
  - `test_role_comes_from_the_report_not_the_arguments`: a worker's call carrying `_actor`, `actor` and `role` arguments is rejected by the input schema or treated as the worker; it never acts as another role.
  - `test_subagent_calling_accept_result_is_refused`.
  - `test_path_outside_the_project_is_refused`, `test_symlink_into_the_data_directory_is_refused`: nothing is stored.
  - `test_prompt_is_logged_for_the_attached_run`, `test_prompt_before_any_run_is_dropped`.
  - `test_subagent_stop_records_usage_for_its_attempt`: with the fixture transcript; `usage` then shows the worker's tokens.
  - `test_health_needs_no_session`.
- [ ] Implement. Run the suite. Expected: all pass. Commit.

### Task 7: Server process, configuration and control channel

**Files:** Create `server/arf/config.py`, `server/arf/control.py`, `server/arf/serverd.py`, `server/tests/test_serverd.py`. Modify `server/pyproject.toml` (script `arf-server = "arf.serverd:main"`).

**Interfaces — produces:**
- `arf.config.Config(data_dir: Path, port: int, session_command: list[str])`; `data_dir() -> Path` (from `ARF_DATA_DIR` or the default); `load(data_dir: Path) -> Config` and `save(config: Config) -> None`, reading and writing `<data_dir>/config.toml` with keys `port`, `session_command` and `store` (`"file"` or `"cyoda"`). A missing file gives the defaults with an empty command. `Config` carries `store: str`; until Task 13 the default is `"file"`.
- Data directory layout: `config.toml`, `ledger/` (the `FileLedger` root), `packs/`, `heldout/`, `sessions.json`, `control.sock`, `server.log`, `server.pid`.
- `arf.control.serve(sock_path: Path, handler: Callable[[dict], dict]) -> threading.Thread` and `arf.control.request(sock_path: Path, message: dict, timeout: float = 10.0) -> dict`: one JSON object per line each way over a Unix socket with mode `0600`. A handler exception is returned as `{"error": message}`.
- Control operations handled by the server: `{"op": "register_session", "root_pid", "project"}` → `{"session"}`; `{"op": "unregister_session", "session"}`; `{"op": "register_pack", "source", "accept_changes"}` → `{"name", "hash", "adopted_checker"}` or `{"changes": [...]}`; `{"op": "import_heldout", "pack", "source"}` → `{"path"}`; `{"op": "export", "run"}` → `{"path"}` (the run's events as JSON Lines under `<data_dir>/exports/`); `{"op": "status"}` → `{"pid", "port", "sandbox", "sessions", "packs"}`; `{"op": "stop"}`.
- `arf.serverd.main(argv=None) -> int`: builds the service (`hidden=[data_dir]`, `heldout_root=<data_dir>/heldout`), starts the control thread, a timer thread calling `service.expire_due()` every 30 seconds, and `uvicorn` on `127.0.0.1:<port>`. It refuses to start when `server.pid` names a live server, and logs the sandbox kind at start-up, with a warning line when it is `none`.

- [ ] Failing tests, each starting `arf-server` as a subprocess on a free port with a temporary `ARF_DATA_DIR`:
  - `test_server_starts_and_answers_health`, `test_status_over_the_control_socket`.
  - `test_data_directory_is_private`: mode `0700`; the socket `0600`.
  - `test_register_pack_and_changed_pack`: a first registration returns a hash; after an edit the reply holds `changes`; with `accept_changes` it returns a new hash.
  - `test_register_pack_adopts_a_shipped_checker`.
  - `test_registration_survives_a_restart`: register the test process, stop the server, start it again, and a call from the test process succeeds.
  - `test_second_server_refuses_to_start`.
  - `test_import_heldout_copies_outside_the_project`.
  - `test_export_writes_a_replayable_file`: the exported file replays through `FileLedger.replay`.
  - `test_startup_warns_without_a_sandbox`: with `kind` forced to `none` through an environment variable `ARF_SANDBOX=none`, `server.log` holds the warning.
- [ ] Implement. `ARF_SANDBOX=none` is honoured by `arf.sandbox.kind()` and documented as the way to run without a sandbox. Run the suite. Expected: all pass. Commit.

### Task 8: Launcher and setup

**Files:** Create `server/arf/launcher.py`, `bin/arf-setup`, `server/tests/test_launcher.py`. Modify `server/pyproject.toml` (script `arf = "arf.launcher:main"`).

**Interfaces — consumes:** `arf.config`, `arf.control.request` (Task 7).

**Interfaces — produces:**
- `arf [-- extra session args]`: ensures the server is running (starting `arf-server` detached and waiting for `/health`), offers each directory under `./packs` holding a `pack.toml` to `register_pack`, starts `config.session_command + ["--plugin-dir", str(plugin_dir())] + extra args` with the current directory as its working directory, sends `register_session` with the child's PID and the directory, waits for the child, sends `unregister_session`, and exits with the child's status.
- When `register_pack` replies with `changes`, the launcher prints them and asks `Register the changed pack <name>? [y/N]` on the terminal. `N` keeps the registered copy and continues. When standard input is not a terminal, it keeps the registered copy and prints that it did.
- `arf.launcher.plugin_dir() -> Path`: the directory of the installed package's `plugin/` folder, or `ARF_PLUGIN_DIR` when set.
- `arf setup [--session-command CMD...]`: creates the data directory, writes `config.toml`, and prints the data directory, the installed code's location (which contains the plugin), and the statement that a session sandbox must not grant access to the first, and must grant read but not write access to the second. Without `--session-command` on a terminal it asks for the command; the default is `claude`.
- `arf status`, `arf stop`, `arf pack add PATH [--accept-changes]`, `arf heldout import PACK PATH`, `arf export RUN`.
- `bin/arf-setup` (POSIX shell, at the repository root): runs `uv tool install --force <repository root>/server`, then `arf setup "$@"`.

- [ ] Failing tests, with a temporary `ARF_DATA_DIR` and a stand-in session command (`python -c` scripts):
  - `test_setup_writes_config_and_prints_paths`.
  - `test_launcher_starts_the_server_and_runs_the_command`: the stand-in writes a marker file; the launcher's exit status is the stand-in's.
  - `test_launched_command_is_the_registered_session`: the stand-in posts a report and a `status` call and prints the result; it succeeds. The same script run directly, not through the launcher, gets `403`.
  - `test_extra_arguments_reach_the_command`.
  - `test_plugin_is_loaded_through_plugin_dir`: the stand-in records its arguments; they hold `--plugin-dir` followed by a directory containing `.claude-plugin/plugin.json`.
  - `test_packs_in_the_project_are_registered`.
  - `test_changed_pack_is_kept_when_not_a_terminal`: output names the pack and says the registered copy is kept; the registered hash is unchanged.
  - `test_session_is_unregistered_on_exit`.
  - `test_missing_session_command_is_reported`: exit status 2 and a message naming `arf setup`.
  - `test_setup_script_is_posix_and_installs_from_its_own_root`: `sh -n bin/arf-setup` passes, and the script resolves the repository root from its own path.
- [ ] Implement. Run the suite. Expected: all pass. Commit.

### Task 9: Plugin files, role instructions and user documentation

**Files:** Create, all under `server/arf/plugin/`: `.claude-plugin/plugin.json`, `.mcp.json`, `hooks/hooks.json`, `agents/{worker,referee,checker-author}.md`, `skills/{run,status,pack,conformance}/SKILL.md`. Create `docs/USING.md`, `server/tests/test_plugin_files.py`. Modify `server/pyproject.toml` (include the `plugin/` tree, dotfiles too, in the wheel), `README.md`.

**Content decisions:**
- `.mcp.json`: one server `ledger`, type `http`, URL `http://127.0.0.1:${ARF_PORT:-47615}/mcp`.
- `hooks/hooks.json`: hooks of type `http` to `http://127.0.0.1:${ARF_PORT:-47615}/hook` for `PreToolUse` (matcher `mcp__plugin_arf_ledger__.*`), `UserPromptSubmit`, `SubagentStop` and `Stop`. No command hooks.
- Agents: each file's `tools` lists that role's ledger tools from the design's tool table, by full name. `worker` and `checker-author` also get `Read`, `Write`, `Edit`, `Bash`, `Glob`, `Grep`; `referee` also gets `Read`, `Bash`, `Glob`, `Grep`. Each names a `model`.
- Role instructions state the role's job and tools, ask for writing that is concise, accurate and understandable with completeness over brevity, tell the agent to record findings in the ledger and cite IDs, and put the shared part first. The checker-author's instructions say to work from `target_spec` alone and to read nothing under the run's working directories. The referee's say to judge only its assigned check.
- `skills/run/SKILL.md`: `/arf:run <pack> [--tier T]`. Checks `status` first; if the ledger tools are missing or refused, tells the owner to start the session with `arf`. Asks the owner for the collaboration mode, calls `start_run`, and describes the fixed rules of section 6 and the open craft, with no mandatory opening move, wave structure or stall rule. `skills/status/SKILL.md` reports `run_state` and `usage`. `skills/conformance/SKILL.md` walks the session-layer cases of section 10 and prints each outcome.
- `skills/pack/SKILL.md`: `/arf:pack <name>`. Guides writing a new pack into the project's `packs/<name>/`: the target statement and claim format; instances, their parameters and tiers; the checker's command template and exit-code map; fixtures as `case.toml`, input files and `expected.json`, including negative controls; `[score]`, `[review]` and `[access]`. It ends by running `arf-pack-validate` and fixing what it reports. It says that the checker itself is not written here: it comes from the checker-first process in a run.
- `docs/USING.md`: install and setup, that the plugin is loaded only into sessions started with `arf` and is never enabled in Claude Code's settings, starting a session with `arf`, writing a pack with `/arf:pack`, a first run on the toy pack, what a session sandbox adds and what is lost without one, the residual risks of section 3, and that a branch target's checker author is blind by instruction only.

- [ ] Failing tests in `test_plugin_files.py`:
  - `test_json_files_parse_and_name_the_plugin`: `plugin.json` name is `arf`.
  - `test_hooks_are_http_reports_only`: every hook has type `http` and the `/hook` URL; the four events are present; the `PreToolUse` matcher matches `mcp__plugin_arf_ledger__submit_candidate` and not `mcp__other__x`.
  - `test_agent_tools_match_the_tool_table`: for each agent file, the ledger tools in its front matter equal the tools `ENTITLED` gives that role; no agent lists an owner tool.
  - `test_agent_names_match_the_role_mapping`: the three file names with the `arf:` prefix equal the keys of `ROLE_OF_AGENT_TYPE`.
  - `test_skills_have_front_matter`: each of `run`, `status`, `pack` and `conformance` has `name` and `description`.
  - `test_plugin_files_ship_in_the_wheel`: `uv build --project server --wheel` into a temporary directory produces a wheel that contains `arf/plugin/.claude-plugin/plugin.json`, `arf/plugin/.mcp.json` and `arf/plugin/hooks/hooks.json`.
  - `test_repository_root_is_not_a_plugin`: the repository root has no `.claude-plugin` directory, no `.mcp.json` and no `hooks/hooks.json`, so opening the repository in Claude Code loads nothing.
  - `test_using_names_the_residual_risks`: `docs/USING.md` contains the headings `Without a session sandbox` and `What an agent can still do`.
- [ ] Write the files. Update the README's status, layout and getting-started sections for `bin/arf-setup`, `arf` and `/arf:pack`.
- [ ] Run the suite. Expected: all pass. Commit.

### Task 10: Conformance over the wire, and CI

**Files:** Create `server/tests/conformance/test_process_gate.py`, `server/tests/conformance/test_end_to_end_http.py`. Modify `.github/workflows/ci.yml`.

Each case drives a real `arf-server` subprocess through the launcher, with stand-in session scripts as the session and as an agent's shell command.

- [ ] `test_process_gate.py`, each asserting the refusal and that an export of the run is unchanged:
  - `test_shell_command_inside_the_session_cannot_call_the_server`: a child process of the registered session posts a report and a call.
  - `test_second_session_started_inside_the_first_is_refused`: the stand-in session starts another copy of itself, which calls the server.
  - `test_process_outside_any_session_is_refused`.
  - `test_owner_action_from_a_subagent_report_is_refused`.
  - `test_report_naming_an_undefined_agent_type_is_refused`.
  - `test_call_with_a_reused_tool_use_id_is_refused`.
  - `test_project_pack_edit_mid_run_changes_no_verdict`.
  - (S) `test_checker_draft_cannot_read_or_change_the_data_directory`: a draft that tries to append to `events.jsonl` and read `config.toml` fails its self-test, and the chain still verifies.
- [ ] `test_end_to_end_http.py::test_toy_run_over_http_replays`: the Task 14 toy run of the core plan, driven through the launcher and HTTP with synthetic reports for two checker authors, three workers and the main session; then `arf export` and `FileLedger(new_root).replay(...)` give equal `query` results for every kind.
- [ ] `test_end_to_end_http.py::test_review_run_over_http_replays`: the same on the `review` tier with two referees and one reproduced defect.
- [ ] CI: both jobs run the whole suite. Run it locally. Expected: all pass. Commit.

### Task 11: Event-sourced ledger base, Cyoda instance and client

**Files:**
- Create: `server/arf/ledger/eventstore.py`, `server/arf/cyoda/__init__.py`, `server/arf/cyoda/instance.py`, `server/arf/cyoda/client.py`, `server/arf/cyoda/definitions/models/<Kind>.json` (one sample entity per kind in `KINDS`, plus `Event.json`), `server/arf/cyoda/definitions/workflows/{Attempt,Target}.json`, `server/tests/cyoda/conftest.py`, `server/tests/cyoda/test_instance.py`, `server/tests/ledger/test_eventstore.py`
- Modify: `server/arf/ledger/filestore.py`, `server/pyproject.toml` (include `definitions/` in the wheel)

**Interfaces — produces:**
- `arf.ledger.eventstore.EventLedger`: everything `FileLedger` does today except where events and artifacts are kept. Subclasses implement `_load_events() -> list[dict]`, `_append_event(event: dict) -> None` (raises to refuse the operation; nothing changes in memory when it does) and may override `_project(event: dict) -> None`, called after the event is stored and applied. `FileLedger(root)` becomes a subclass with unchanged behaviour and public interface.
- `arf.cyoda.instance.CyodaInstance(data_dir: Path, http_port: int = 47616, grpc_port: int = 47617, admin_port: int = 47618, tenant: str = "arf")`:
  - `provision() -> None`: idempotent. Generates the RSA signing key (`<data_dir>/cyoda/signing.pem`, mode `0600`) when absent, starts the instance, creates the M2M client `ledger-server` with an admin token from `cyoda token` and stores its secret in `<data_dir>/cyoda/client.json` (mode `0600`); on `409 M2M_CLIENT_EXISTS` with no stored secret it resets the secret. Imports and locks every model and imports both workflows with `importMode` `REPLACE`.
  - `start() -> None` (waits for `/readyz`), `stop() -> None`, `client() -> CyodaClient`. The environment and commands are those in `docs/spikes/cyoda-jwt-setup.md`, with SQLite at `<data_dir>/cyoda/cyoda.db`.
- `arf.cyoda.client.CyodaClient(base_url: str, tenant: str, client_id: str, client_secret: str)`: `create(model: str, data: dict) -> str`, `get(entity_id: str) -> dict` (with `meta.state`), `update(entity_id: str, data: dict, transition: str | None = None) -> None`, `list(model: str) -> list[dict]` (every entity, following pagination), `audit(entity_id: str) -> list[dict]`. It obtains a `client_credentials` token and renews it before expiry and on a `401`. Credentials are sent in headers, never on a command line. `CyodaError(status: int, body: str)` for any other failure.
- Workflows: `Attempt.json` has one state per `ATTEMPT_STATES` and one manual transition per pair in `guards.TRANSITIONS`, named `to_<state>`; `Target.json` has one state per `TARGET_STATES` and manual transitions for every forward move, named `to_<state>`. No criteria and no processors: the guards run in the server.

- [ ] Failing tests in `test_eventstore.py`: the whole existing ledger suite must still pass against `FileLedger`; add `test_refused_append_changes_nothing` (a subclass whose `_append_event` raises leaves `export()` and every `query` unchanged) and `test_project_is_called_once_per_event_in_order`.
- [ ] `cyoda/conftest.py`: a session-scoped (C) fixture that provisions a `CyodaInstance` in a temporary data directory on free ports and stops it afterwards.
- [ ] Failing (C) tests in `test_instance.py`:
  - `test_provision_is_idempotent`: a second `provision()` succeeds and the stored secret still works.
  - `test_unauthenticated_request_is_refused`: `401` with no token.
  - `test_create_get_update_and_transition`: an `Attempt` entity starts in `open`; `update(..., transition="to_candidate")` gives `meta.state == "candidate"`.
  - `test_transition_outside_the_graph_is_refused`: `to_verified` from `open` raises `CyodaError`.
  - `test_workflow_graph_matches_the_guards`: the pairs in `Attempt.json` equal `set(guards.TRANSITIONS)`.
  - `test_token_is_renewed`: with the client's token replaced by an expired one, the next call succeeds.
  - `test_list_returns_every_entity`: 250 created entities are all listed.
  - `test_secret_files_are_private`: mode `0600`.
- [ ] Implement. Run the suite. Expected: all pass, (C) tests included where `cyoda` is installed. Commit.

### Task 12: The Cyoda ledger and replay parity

**Files:** Create `server/arf/cyoda/ledger.py`, `server/tests/cyoda/test_ledger.py`, `server/tests/cyoda/test_parity.py`.

**Interfaces — consumes:** `EventLedger`, `CyodaClient` (Task 11).

**Interfaces — produces:**
- `arf.cyoda.ledger.CyodaLedger(client: CyodaClient, artifacts_root: Path)`, an `EventLedger`:
  - `_append_event` creates one `Event` entity holding the event (its `seq`, `prev` and the event itself as a JSON string, so no value is reshaped by Cyoda).
  - `_load_events` lists the `Event` entities, orders them by `seq`, and the base class verifies the chain and replays them under the guards. A gap or duplicate `seq` raises `ChainError`.
  - `_project` keeps one Cyoda entity per ledger record in step: it creates the entity when a record is created, writes the record's current content on every change, and fires `to_<state>` when an Attempt's or a Target's state changes. The record's acting agent is in the entity data, since Cyoda records the server's client as the actor. Each entity carries the ledger ID in a field `ledger_id`.
  - `resync() -> int`: called after loading; brings entities that are behind the event log up to date and returns how many it changed. The event log is the record; entities are derived from it.
  - Artifact bytes stay on disk under `artifacts_root`.

- [ ] Failing (C) tests in `test_ledger.py`:
  - `test_ledger_suite_runs_on_cyoda`: the cases of `server/tests/ledger/test_ledger.py` and `test_workflow.py`, parametrised over a `CyodaLedger` on a fresh tenant per test.
  - `test_state_survives_a_new_ledger_object`: a second `CyodaLedger` on the same instance has equal `query` results for every kind and an equal `export()`.
  - `test_cyoda_entities_follow_the_ledger`: after a toy run, each Attempt's Cyoda `meta.state` equals its ledger state, and its entity data equals the ledger record.
  - `test_refused_operation_writes_nothing_to_cyoda`: a `GuardError` leaves the count of `Event` entities unchanged.
  - `test_resync_repairs_a_projection_that_fell_behind`: with `_project` made to raise once after the event was stored, a new `CyodaLedger` reports one resynced entity and the entity then matches.
  - `test_long_and_unusual_text_round_trips`: a 200,000-character claim and text holding quotes, newlines and non-ASCII characters read back equal.
  - `test_missing_event_is_reported`: with one `Event` entity removed through the client, opening raises `ChainError`.
- [ ] Failing (C) tests in `test_parity.py`:
  - `test_toy_run_on_cyoda_replays_through_the_file_ledger`: the toy end-to-end run of the core plan on a `LedgerService` over `CyodaLedger`; then `FileLedger(tmp).replay(ledger.export())` gives equal `query` results for every kind.
  - `test_review_run_on_cyoda_replays_through_the_file_ledger`.
  - `test_tampered_cyoda_export_fails_replay`.
- [ ] Implement. Run the suite. Expected: all pass. Commit.

### Task 13: Cyoda as the server's store

**Files:** Modify `server/arf/serverd.py`, `server/arf/config.py`, `server/arf/launcher.py`, `server/tests/test_serverd.py`, `server/tests/test_launcher.py`, `server/tests/conformance/test_end_to_end_http.py`, `.github/workflows/ci.yml`, `docs/USING.md`, `README.md`.

**Interfaces — produces:**
- `Config.store` defaults to `"cyoda"`. With `"cyoda"`, `arf-server` starts the `CyodaInstance` as its child, builds the service over `CyodaLedger`, and stops Cyoda when it stops. With `"file"` it uses `FileLedger` as before. `status` over the control socket and the `status` tool report the store.
- `arf setup` provisions Cyoda (`CyodaInstance.provision()`) when the store is `cyoda`, and reports the path of the `cyoda` binary it found. When `cyoda` is not on `PATH`, it stops with the install command from `cyoda help install`, pinned to `v0.9.1`.
- `arf export RUN` works on either store.

- [ ] Failing tests:
  - (C) `test_server_runs_on_cyoda_by_default`: after `arf setup`, `status` reports store `cyoda` and a Cyoda process that is a child of the server.
  - (C) `test_stopping_the_server_stops_cyoda`.
  - (C) `test_state_survives_a_server_restart_on_cyoda`: a run started before the restart is returned by `run_state` after it.
  - `test_setup_without_cyoda_names_the_install_command`: with `PATH` emptied of `cyoda`, exit status 2 and the pinned install command in the output.
  - `test_file_store_is_still_available`: `store = "file"` in `config.toml` starts no Cyoda.
  - (C) `test_cyoda_api_is_closed_to_the_session`: a request from the test process to Cyoda's HTTP port with no token gets `401`.
  - Parametrise `test_toy_run_over_http_replays` and `test_review_run_over_http_replays` over both stores, the `cyoda` case marked (C).
- [ ] CI: on both runners, install `cosign` and cyoda `v0.9.1` with the release's `install.sh` and `CYODA_COSIGN_VERIFY=required` before the tests, as in `docs/spikes/cyoda-jwt-setup.md`, and add a step that fails when `cyoda` is not on `PATH`, so the (C) tests are known to run.
- [ ] Update `docs/USING.md` and the README: Cyoda as a prerequisite, where its data lives, and the `store` setting.
- [ ] Run the suite. Expected: all pass. Commit.

### Task 14: With the owner — install, session conformance and the smoke-tier checker

**Files:** Modify `packs/covering-designs/pack.toml`; create `packs/covering-designs/checker`; create `docs/conformance/session-layer.md`.

These steps need the owner at the keyboard and a model. They are not run in CI.

- [ ] The owner runs `bin/arf-setup --session-command <their command>` outside any sandbox, grants their session sandbox read access to the installed code's location, then runs `arf` in a scratch project holding the toy pack, and confirms `/arf:status` reports the session, the sandbox and store `cyoda`.
- [ ] The owner starts a session the usual way, without `arf`, and confirms it shows no `arf` skills, agents, MCP server or hook activity.
- [ ] The owner runs `/arf:conformance` in a sandboxed session. Record each case's outcome in `docs/conformance/session-layer.md` as it stands. A failing case is fixed test-first in the task that owns the code, and the case is run again.
- [ ] In a session on this repository, the owner starts a run on `covering-designs`, tier `smoke`. Two `checker-author` agents each submit a checker written from `SPEC.md` Part 2. Resolve any disagreement `compare_checkers` reports, and the owner freezes one.
- [ ] Write the frozen checker's bytes to `packs/covering-designs/checker`, and its hash and the two authors' IDs to `[checker]` in `pack.toml`. Confirm `uv run --project server arf-selftest packs/covering-designs -- packs/covering-designs/checker` passes all 17 fixtures.
- [ ] Add a test `test_covering_designs_ships_a_frozen_checker` to `server/tests/test_pack.py`: the manifest's `sha256` equals the file's hash, `authors` has two entries, and registering the pack adopts the checker. Run the suite. Expected: all pass. Commit.
