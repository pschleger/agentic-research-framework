# SDD ledger — plan: docs/superpowers/plans/2026-11-29-plugin-runtime.md
Spec: docs/superpowers/specs/2026-11-28-plugin-core-design.md (read; written this session), docs/ledger-cyoda.md, docs/spikes/.
Branch: plugin-runtime. Merge base: 355c695 (main).

## Pre-flight
| Tasks | Produces vs consumes | Finding |
| --- | --- | --- |
| T1 -> T2, T3 | LedgerService(ledger, packs) gains hidden (T2), heldout_root (T2), clock (T3) | additive keyword arguments; no conflict |
| T1 -> T7 | PackRegistry.register / PackChanged.changes / adopt_shipped_checker vs control op register_pack | agree |
| T2 -> T7 | ARF_SANDBOX=none is named in T7 but belongs to arf.sandbox.kind() | Ruling: T2 implements ARF_SANDBOX=none in kind() — T7's test needs it and T2 owns the module — cost if wrong: none |
| T4 -> T6 | SessionRegistry.session_for binds root-or-descendant; T6 tests register os.getpid() as root | agree; T6's conftest must make the test process the first caller |
| T4 -> T6 | Session.project used by resolve_input | agree |
| T5 -> T6 | ReportStore.caller(session_id, tool_use_id, tool) | agree |
| T7 -> T13 | Config.store default "file" then "cyoda" | agree, stated in both |
| T8 -> T9 | plugin_dir() points at server/arf/plugin, created in T9 | T8 tests need a plugin dir before T9 exists. Ruling: T8 creates server/arf/plugin/.claude-plugin/plugin.json (name arf) as the minimum; T9 fills the rest — cost if wrong: none |
| T9 | .mcp.json and hooks.json use ${ARF_PORT:-47615} | env expansion in hook URLs is unverified, and a sandboxed session's environment is sanitised. Ruling: plugin files carry the literal port 47615; when Config.port differs, the launcher (T8) passes --plugin-dir a generated copy of the plugin with the port substituted — keeps the design's "owner can change the port" without relying on unverified expansion — cost if wrong: one small copy step to delete |
| T11 -> T12 | EventLedger hooks _load_events/_append_event/_project | agree |
| T12 | "fresh tenant per test" for the parametrised ledger suite | Ruling: any per-test isolation the implementer can make reliable is acceptable (fresh tenant, or a fresh instance per module) — the plan's aim is isolation, not tenants — cost if wrong: slower tests |
| every task | own text agrees with itself | T3 named filestore UPDATABLE needlessly (fixed in plan before start); others agree |
| environment | this session and its subagents run inside a macOS sandbox | `ps` and `pkill` are not permitted, a nested sandbox-exec fails, lsof and proc_pidpath work, cyoda runs. (S) Seatbelt tests are skipped here and run in macOS CI. Carried in every dispatch. |

Task 1: minor (deferred): file_defect runs reproduction with the frozen checker artifact without re-hashing it (run_check does verify).
Task 1: minor (deferred): adopt_shipped_checker writes drafts before a freeze that can be refused, leaving orphan drafts that block later freezes on that target.
Task 1: minor (deferred): the registered pack copy is writable by programs run against it (e.g. __pycache__), which would change the tree hash and refuse later checks.
Task 1: minor (deferred): pack-name check duplicated between service.pack and registry._is_name.
Task 1: minor (deferred): a malformed current.json raises JSONDecodeError out of the registry instead of a pack error.
Task 1: minor (deferred): one over-long line in server/tests/service/test_checks.py.
Task 1: note: implementer made {checker} in the reproduce command resolve to the frozen artifact, and rewrote test_checkrun_records_the_fixtures_as_found as a refusal test (tree hash covers fixtures); reviewer judged both justified.
Task 1: complete (commits d0d9c24..e426c7f, review clean)

Task 2: review: spec ❌ on Linux — 1 Important (bubblewrap leaks hidden paths via host /proc; no PID namespace), 7 Minor.
Task 2: minor (deferred): a hidden path that is a file is skipped under bubblewrap (is_dir() filter), so it stays readable there.
Task 2: minor (deferred): (S) tests test_network_is_denied and test_checker_cannot_read_the_ledger cannot tell "denied" from "interpreter failed to start"; need a positive control or an assertion on the denial itself.
Task 2: minor (deferred): CI asserts Seatbelt availability on macOS but not bubblewrap on Ubuntu; bwrap arguments may never execute anywhere.
Task 2: minor (deferred): TMPDIR is not writable in sandboxed runs; a checker using tempfile fails with error. Consider TMPDIR=workdir.
Task 2: minor (deferred): escape routes not addressed — Seatbelt job-creation/mach lookups (launchctl submit); bubblewrap unix sockets (/run/user/<uid>/bus, docker.sock).
Task 2: minor (deferred): {heldout} placed before {checker} raises KeyError at self-test time rather than a load-time problem.
Task 2: minor (deferred): the [heldout]-table test is written twice in pack.py.
Task 2: note: Seatbelt profile and bwrap arguments have never been executed (sandboxed session); first real run is CI.
Task 2: fix round 1/5 (1 addressed, 0 open — bubblewrap /proc leak; commits cd606cd..1a82af0)
Task 2: minor (deferred): on macOS a sandboxed program can still signal other processes of the same user, including the server ((deny signal (target others)) not added).
Task 2: complete (commits e426c7f..1a82af0, review clean)

Task 3: review: spec ✅, 1 Important (timebox_minutes unvalidated; a bad value breaks expire_due for every attempt), 3 Minor.
Task 3: Ruling: an expired attempt keeps its claimed_by field — the ledger releases only open attempts, expired is terminal, and nothing reads the claim afterwards; the design's "releases the claim" is met in effect because the worker can do nothing further — cost if wrong: one ledger rule to relax so release is allowed on expiry.
Task 3: minor (deferred): no boundary test for expires_at == now, nor for several due attempts or a due/not-due mix.
Task 3: minor (deferred): test_open_attempt_past_its_timebox_expires does not check the service actor, and its pytest.raises(GuardError) is unscoped.
Task 3: minor (deferred): if one transition in expire_due raises, attempts already expired in that call are not returned; revisit when the server's timer calls it.
Task 3: fix round 1/5 (1 addressed, 0 open — timebox_minutes validation; commits b3d28b5..7fcc6cd)
Task 3: complete (commits 1a82af0..7fcc6cd, review clean)

Task 4: review: spec ✅, 2 Important (Linux start time moves with wall-clock steps; lsof resolved through PATH), 5 Minor.
Task 4: minor (deferred): peer_pid matches ports only, not addresses; a same-user socket with the same port pair on another local address makes the lookup ambiguous (None) and can lock the session out.
Task 4: minor (deferred): session_for stops at the first session whose bound pid matches a stale/reused pid instead of checking other unbound trees.
Task 4: minor (deferred): registry state changes in memory before _save; .partial not fsync'd before os.replace.
Task 4: minor (deferred): untested cases — root itself binding, nested unbound roots, two holders of the client socket, concurrent session_for.
Task 4: minor (deferred): lazy _libproc setup is not under a lock (harmless).
Task 4: note for final review: the lsof-on-PATH finding generalises — check that sandbox-exec, bwrap, cyoda and any other program the server itself runs are resolved by absolute path or from a PATH agents cannot write.
Task 4: fix round 1/5 (2 addressed, 0 open — Linux start time, lsof absolute path; commits 7c4e188..dc71e96)
Task 4: complete (commits 7fcc6cd..dc71e96, review clean)

Task 5: review: spec ✅, 1 Important (read_usage crashes on a transcript truncated mid-UTF-8-character), 7 Minor. conftest change (register only dirs with pack.toml) judged justified.
Task 5: minor (deferred): mixed naive/aware timestamps raise TypeError in read_usage; reject naive in _parse_time.
Task 5: minor (deferred): ReportStore.add raises bare KeyError/TypeError on a payload without tool_use_id or a non-dict; the HTTP layer must handle it (carried to Task 6).
Task 5: minor (deferred): refusal message "unknown agent type" is misleading when agent_id is missing.
Task 5: minor (deferred): agent_id/agent_type present with null count as main session (spec says absent); empty or non-string agent_id accepted.
Task 5: minor (deferred): elapsed time ignores later records of an already-counted message.
Task 5: minor (deferred): old reports pruned only on add.
Task 5: minor (deferred): tests do not check that caller actually waited ~wait_s, nor that another session's report survives a miss.
Task 5: fix round 1/5 (1 addressed, 0 open — mid-character truncation in read_usage; commits 70602d1..818076d)
Task 5: complete (commits dc71e96..818076d, review clean)

Task 6: note: installed mcp SDK is 2.3.0 (spikes used 1.15); the SDK does not validate arguments against inputSchema, so tools.arguments() does.
Task 6: review: spec ❌ — 1 Critical (gate bypass via X-Forwarded-For under uvicorn's default proxy_headers, reproduced), 2 Important (case-insensitive path gets past data-directory containment; lone-surrogate prompt / NUL transcript path gives 500), 5 Minor.
Task 6: minor (deferred): read_bytes on a FIFO inside the project blocks a worker thread forever; require a regular file.
Task 6: minor (deferred): a path containing NUL comes back as a JSON-RPC internal error rather than a GuardError tool error.
Task 6: minor (deferred): app reads service._lock (private) to find an agent's attempt; wants a public LedgerService method.
Task 6: minor (deferred): counted_lock is held during transcript I/O; seen is updated before record_usage, so a failed record loses tokens.
Task 6: minor (deferred): query over HTTP cannot filter Artifacts by their `kind` field (name clash with the kind argument); needs a service.py change.
Task 6: note: close_route and submit_review accept neither path nor text (content optional there).
Task 6: minor (deferred): a hard link inside the project to a data-directory file passes the path check (only directories are compared); needs the data directory reachable to create, i.e. an unsandboxed session.
Task 6: fix round 1/5 (3 addressed, 0 open — forwarded-header gate bypass (re-reproduced: 200 at base, 403 at head), case-variant containment, malformed-report 500s; commits 1e133e0..40f3841)
Task 6: minor (deferred): _within returns False when the root cannot be stat'ed, so a missing data directory lets paths through (harmless while the server runs).
Task 6: carry to Task 7: the server entry point must start uvicorn through arf.app.uvicorn_config (host 127.0.0.1, proxy_headers False).
Task 6: complete (commits 818076d..40f3841, review clean)

Task 7: note: export writes the whole ledger event log (a subset cannot replay through the hash chain); status.sessions lists {session, project, run}; SessionRegistry.all() added; control paths must be absolute; shared test client moved to server/tests/ledger_client.py.
Task 7: review: spec ✅, 1 Important (import_heldout swaps the held-out directory outside the service lock), 8 Minor.
Task 7: Ruling: the fix adds a public LedgerService way to run code while no tool call is in progress, used by the swap and by export — avoids a second reach into a private lock — cost if wrong: one small method to inline.
Task 7: minor (deferred): import_heldout does not refuse a source that is, contains, or lies inside the data directory.
Task 7: minor (deferred): control accept loop has no exception handling; an OSError from accept() kills the control channel for the server's life.
Task 7: minor (deferred): one control lock serialises status and stop behind long operations; client's 10 s timeout fires first.
Task 7: minor (deferred): SIGTERM leaves server.pid and control.sock behind (harmless for the next start).
Task 7: minor (deferred): non-daemon connection threads with a 30 s idle timeout can keep an old process answering after a new server starts.
Task 7: minor (deferred): test `launch` teardown stops at the first failing stop, leaving later servers running.
Task 7: minor (deferred): no test that the expiry loop survives an expire_due exception; running_server() untested.
Task 7: fix round 1/5 (1 addressed, 0 open — held-out swap under LedgerService.quiesced(); commits 8f3a995..fc2ee96)
Task 7: minor (deferred): if the second rename in the held-out swap fails, the old copy is deleted by the finally and the held-out directory is lost.
Task 7: minor (deferred): app.py held_attempt still uses service._lock directly; could use quiesced().
Task 7: complete (commits 40f3841..fc2ee96, review clean)

Task 8: review: spec ✅ except one brief-listed assertion missing; 3 Important (session registered after the child starts — window in which Claude loses its tools and another process could bind; launch aborts while another session's check runs; arf setup prints too narrow an installed-code path), 6 Minor.
Task 8: Ruling: fix round may change serverd.py and service.py (Task 7/1 code) so register_session, unregister_session, status and stop do not wait behind long control operations, and adopt_shipped_checker checks the manifest before taking the service lock — the findings span the launcher and the server — cost if wrong: none.
Task 8: minor (deferred): the direct-run 403 test runs after unregistration, so it does not show that a process outside a live session's tree is refused.
Task 8: minor (deferred): Ctrl-C reaches the child twice (terminal foreground group plus forwarding).
Task 8: minor (deferred): SIGHUP and SIGQUIT are not handled; the session stays registered and the temporary plugin copy leaks.
Task 8: minor (deferred): the rewritten plugin copy for a non-default port sits in $TMPDIR, writable from the session; setup's text could say so.
Task 8: minor (deferred): the server's stderr goes to /dev/null, so a crash before logging starts loses its traceback.
Task 8: fix round 1/5 (3 addressed, 1 open — installed-code path omits sys.base_prefix; commits 2a73e60..391337c)
Task 8: Ruling: the gate's inherited signal dispositions (SIGPIPE/SIGXFSZ ignored, SIGINT traceback), graded Minor by the re-reviewer, are fixed in round 2 — the session command is usually a shell wrapper, where an ignored SIGPIPE changes pipeline behaviour for the owner — cost if wrong: a few extra lines in the gate.
Task 8: minor (deferred): stop no longer waits for the control lock, so the server can release its data-directory claim while import_heldout/register_pack/export is still writing, letting a second server start on the same data directory.
Task 8: minor (deferred): a launch-time register_pack still waits (with a notice) behind a queued export or import_heldout.
Task 8: fix round 2/5 (3 addressed, 0 open — sys.base_prefix printed, gate signal dispositions; commits 391337c..e3527dd)
Task 8: minor (deferred): the interrupt-during-registration test relies on fixed 0.5 s sleeps and could be flaky on a slow machine.
Task 8: complete (commits fc2ee96..e3527dd, review clean)

Task 9: review: spec ✅; 2 Important (USING.md overstates protection without a session sandbox; conformance case 7 cannot distinguish pass from fail), 9 Minor.
Task 9: Ruling: five untrue statements in the instructions, graded Minor, are fixed in round 1 — an instruction that misstates the system is a defect in a prose deliverable — cost if wrong: none.
Task 9: Ruling: the design document's sentence "protection falls back to the hash checks" is corrected in the same round — the review showed it is false (unkeyed chain, control socket in the data directory), and the spec must state what is true — cost if wrong: none; it weakens a claim, never strengthens one.
Task 9: FOR FINAL REVIEW (ledger gap, outside Task 9's diff): the verified -> accepted guard does not re-check defects, so a reproduced defect filed after an attempt is verified (possible with optional review slots) does not block accept_result.
Task 9: FOR FINAL REVIEW (design gap): submit_checker self-tests every draft on the pack's fixtures, branch targets included; a branch statement that differs from the pack's target may make its checker impossible to freeze.
Task 9: minor (deferred): /arf:status <other run> re-attaches the session to that run; the skill should tell the coordinator to re-attach to the working run afterwards.
Task 9: minor (deferred): run skill says to name the model per dispatch but not the effort (design §8 says both).
Task 9: minor (deferred): README layout omits arf/config.py and arf/control.py.
Task 9: minor (deferred): no test guards the agents' non-ledger tools (Read/Write/Edit/Bash/Glob/Grep).
Task 9: note: all four skills set disable-model-invocation: true; working-directory convention runs/<run>/<attempt>/, runs/<run>/reviews/, checkers/<target>/.
Task 9: fix round 1/5 (9 addressed, 0 open — sandbox claims in USING.md and the design, conformance case 7, six untrue statements; commits b4c3b00..a139d26)
Task 9: minor (deferred, confirmed real): conformance/SKILL.md:94 puts the prompt right after --allowedTools, which is variadic; the controller hit exactly this in the human-gate spike (the prompt was swallowed and the command produced no output). Put the prompt first or use --allowedTools=<name>.
Task 9: complete (commits e3527dd..a139d26, review clean)

Task 10: review: spec ✅, approved, 6 Minor. All cases passed on first writing (no product defect); each was shown to fail with its rule broken.
Task 10: minor (deferred): the (S) data-directory case has no positive control (a plain checker passing 5/5 in the same session), so under a sandbox it cannot tell the denial from an unrelated failure.
Task 10: minor (deferred): the pack-edit case edits after freeze, so a regression where submission or freezing reads the project's pack would go unnoticed; edit straight after start_run.
Task 10: minor (deferred): conformance fixtures live in a test module (imported with noqa); move to conftest.
Task 10: minor (deferred): request-body building restated between the stand-ins and ledger_client.
Task 10: minor (deferred): a teardown `arf stop` failure can hide the original failure.
Task 10: complete (commits a139d26..a0defe8, review clean)

Task 11: note: cyoda refuses any write over 10 MiB; records must be written with json.dumps(ensure_ascii=True) because cyoda refuses raw unpaired surrogates and U+0000; models without a workflow log a "default workflow substituted" WARN per write; CyodaInstance.start() refuses ports already in use.
Task 11: Ruling: with the Cyoda store, a single ledger event larger than Cyoda's 10 MiB write limit is refused with a clear error and nothing is recorded; artifact bytes (candidates, outputs, checkers, traces) live on disk and are unaffected — the design's "no length limit on any ledger field" cannot hold past the store's limit, and a clean refusal is better than truncation — cost if wrong: a very large brief or claim must be passed as an artifact instead.
Task 11: review: spec ✅ with one plan-level gap; 2 Important (failed provision() orphans cyoda and blocks later starts; Target workflow cannot represent moves freeze_checker makes), 8 Minor. Refactor judged behaviour-preserving.
Task 11: Ruling: targets move forward only — freeze_checker refuses a retired target, and after a freeze the state is active when the target is approved or already active, else checker_frozen; Target.json stays forward-only — the old behaviour moved an active or retired target back to checker_frozen, which looks like a ledger bug and cannot be mirrored in a forward-only workflow — cost if wrong: one guard and two tests to revert.
Task 11: minor (deferred): a pre-existing signing.pem or working client.json with a loose mode is never tightened.
Task 11: minor (deferred): a model whose sample changed is not detected on re-provision (MODEL_ALREADY_LOCKED swallowed); new fields would fail at run time.
Task 11: minor (deferred): if an operation raises after _log, or _project raises, the event is stored but projection is skipped / the caller sees an error; CyodaLedger must state its contract (carried to Task 12).
Task 11: minor (deferred): CyodaClient token state is not thread-safe (costs a retry only).
Task 11: minor (deferred): refused-append test covers 5 of 10 operations.
Task 11: minor (deferred): (C) tests share and mutate one session-scoped instance; the cyoda fixture itself does not skip when the binary is missing.
Task 11: minor (deferred): CyodaError constructed only to parse a body; a Popen failure leaves the log handle open.
OWNER DECISION (2026-11-29, supersedes the Task 11 ruling on the 10 MiB limit): large payloads are chunked into Cyoda edge messages, and an entity holds the message IDs and other metadata. So no ledger event is refused for size on the Cyoda store. Carried to Task 12: when an event's stored form would exceed a safe size, CyodaLedger writes the event's JSON as chunks to edge messages (POST /api/message/new/{subject}, each under the 10 MiB body limit) and the Event entity holds seq, prev, the ordered message IDs, the chunk count, total length and a SHA-256 of the whole; chunks are written before the Event entity, which is the commit point; loading reassembles and verifies the hash; CyodaClient gains message create/get/delete; docs/ledger-cyoda.md states it.
Task 11: fix round 1/5 (1 addressed, 1 open — target states addressed; cyoda take-over adopts a listener without verifying it is the recorded process on this instance's ports, and a recorded-but-not-ready process blocks every start; commits fb81d9d..8a952b5)
Task 11: Ruling: a recorded cyoda process is adopted only when its identity is verified, its recorded ports equal this instance's, and it owns the listening sockets; a verified process on other ports or not ready is stopped and a fresh one started; an unverified process is never signalled or adopted — cost if wrong: an occasional unnecessary restart of the local cyoda.
Task 11: fix round 2/5 (6 addressed, 0 open — recorded cyoda adopted only when verified, on its ports and owning the listening sockets; replaced otherwise; commits 8a952b5..b4dfceb)
Task 11: minor (deferred): a record with pid 2^32+p passes the identity check (ctypes truncation) and os.kill then raises OverflowError; require info.pid == record pid or bound the pid.
Task 11: minor (deferred): no instance test where socket ownership refuses (a verified recorded process on the configured ports while another process answers /readyz); removing _owns_ports would fail no instance test.
Task 11: minor (deferred): a fresh child failing the ownership check is reported as "did not become ready within 30 s".
Task 11: minor (deferred): teardown of test_recorded_instance_on_other_ports_is_not_adopted can NameError or leak an orphan.
Task 11: note for final review: after start() returns nothing re-checks which process holds cyoda's HTTP port; every later request and token renewal (which sends the client secret) goes to whatever holds it, for a fresh child as much as an adopted one. Window before the first authenticated request is ~0.1-1 s.
Task 11: complete (commits a0defe8..b4dfceb, review clean)

Task 12: note: test file named server/tests/cyoda/test_cyoda_ledger.py (basename clash with tests/ledger/test_ledger.py); ledger suites run on both stores through a `ledgers` fixture; test isolation is a pool of tenants on the session instance.
Task 12: review: spec ✅; 1 Important (a lost response on the Event create can store the same seq twice; the ledger then cannot be opened), 7 Minor.
Task 12: Ruling: "problems with derived entities can stop the ledger opening", graded Minor, is fixed in round 1 — the controller's own decision made the event log the record and the entities derived, so a sound log must always open — cost if wrong: none.
Task 12: minor (deferred): a lost response on a record entity's create leaves two entities for one record; a unique key on ledger_id per model would prevent it.
Task 12: minor (deferred): replaying a missed version is quadratic (_Replayed(self._events[:seq]) per version).
Task 12: minor (deferred): _project scans the whole event log on every operation (O(n) per operation).
Task 12: minor (deferred): projection is compared with entities only on the toy run; Review, Defect, mark_reproduced and set_target_state are never compared.
Task 12: minor (deferred): chunk size bound is off by two against the docstring (harmless against the 10 MiB limit).
Task 12: minor (deferred): TenantPool test helper uses CyodaInstance private methods; wants a public "provision another tenant".
Task 12: fix round 1/5 (1 addressed, 1 open — every write outcome correct on a fresh instance and derived-entity damage no longer stops opening; open: provision() reports success on an instance whose Event model was locked without the seq unique key; commits d7a231c..aaaa094)
Task 12: minor (deferred): no test for "lost response, nothing found at that seq, re-raise, not halted", nor for a chunked event with an ambiguous create, nor for a unique-key refusal where the stored event is this one.
Task 12: carry to Task 13: LedgerHalted (a RuntimeError) is not caught by LedgerService or the HTTP layer; it must reach the caller as a tool error naming the cause, and the server needs a way to recover (reopen the ledger) short of a restart, or say plainly that a restart is needed.
Task 12: minor (deferred): the halt check sits in _append_event after the guards, so a later operation that fails its own checks raises GuardError rather than LedgerHalted (still refused, nothing written).
Task 12: fix round 2/5 (4 addressed, 0 open — provisioning refuses a locked Event model without the seq key; damaged entities; doc and halt wording; commits aaaa094..97a5026)
Task 12: complete (commits b4dfceb..97a5026, review clean)

Task 13: review: spec ✅, approved, 8 Minor. Ledger swap on reopen leaves no stale reference; no secret leaks; every behaviour in decisions 3-6 has a test.
Task 13: minor (deferred): control `stop` can arrive while a serial operation or the expiry thread is writing; on the cyoda store the write fails and the ledger halts, and a multi-event operation can be left half applied. Close the store inside quiesced().
Task 13: minor (deferred): a second signal during shutdown can unlink cyoda.pid while Cyoda still runs, leaving an unrecorded orphan and a misleading "port in use" on the next start. Ignore signals during cleanup.
Task 13: minor (deferred): switching stores silently shows an empty ledger (documented, nothing lost); a Cyoda orphan is never stopped while the store is file.
Task 13: minor (deferred): hook reports on a halted ledger return HTTP 500 (log_message/record_usage raise LedgerHalted).
Task 13: minor (deferred): test gaps — unrunnable cyoda_path; --store file with no cyoda on PATH; server-level adoption of an orphaned recorded Cyoda.
Task 13: minor (deferred): store name derived two ways (isinstance in tools.py vs LedgerStore.name).
Task 13: minor (deferred): docs/USING.md offers an unpinned Homebrew install beside the 0.9.1 prerequisite.
Task 13: minor (deferred): untyped LedgerStore signatures; a test helper reaches into CyodaInstance privates.
Task 13: note: Cyoda errors other than a halt reach the tool caller as a JSON-RPC error (they carry status and response body, never a secret). CI steps for macOS are unverified locally.
Task 13: complete (commits 97a5026..2c01314, review clean)
Ruling: the final whole-branch review and its fix wave run now, on Tasks 1-13, before Task 14 — Task 14 needs the owner at the keyboard and should exercise reviewed code; anything Task 14 changes (the shipped checker, the conformance record) gets its own task review — cost if wrong: a small second review at the end.

## Final whole-branch review (range 355c695..2c01314)
Final review: verdict "merge with fixes; not ready for the owner to install". 4 Critical (C1 path check/read race reads data-directory files; C2 checker interpreter and sandbox-exec resolved through the inherited PATH; C3 pack registration follows symlinks; C4 first process in the launched tree binds as the session), 9 Important (I1-I9), 6 Minor, plus triage of the deferred minors. Findings and rulings handed to the fix wave: final-findings.md.
Final: Ruling: C2 — executed programs get a PATH recorded by `arf setup` (`exec_path`, default /usr/bin:/bin:/usr/sbin:/sbin, extended with --exec-path), never the launching shell's; sandbox-exec and bwrap by fixed path — cost if wrong: an owner must add a toolchain directory explicitly.
Final: Ruling: C4 — bind only a process whose executable is under a location recorded at setup (`session_executable`, from the real path of `claude`), with no such process between it and the root — implements what the design already says — cost if wrong: an unusual Claude install needs --session-executable.
Final: Ruling: I2 — the execution sandbox denies reads under the owner's home directory except the working directory, given paths and the exec_path toolchains — the design's section 7 reads as an allow-list — cost if wrong: a checker that needs a file under home needs its directory listed.
Final: Ruling: I3 — a shipped checker is frozen only on the owner's answer at the launcher (or --adopt-checker), after its fixtures pass; registration alone never adopts — cost if wrong: one extra prompt on first registering a pack that ships a checker.
Final: Ruling: I4 — re-registering a pack whose [checker], [target], [score] tables or instance parameters changed is refused while that target version has a frozen checker; the owner raises [target] version — the design says changing a checker means a new target version — cost if wrong: a harmless manifest edit needs a version bump.
Final: Ruling: I5 — accept also requires no reproduced defect on the current revision; verified -> refuted (coordinator) and verified -> open (service) are added so such an attempt can leave verified — cost if wrong: two transitions to remove.
Final: Ruling: I9 (a branch target's checker must pass the scoring target's fixtures) — no code change; stated as a limitation in USING.md and the design; needs the owner's design decision — cost if wrong: branch results cannot be verified until decided.
Final: Ruling: I7 — the Ubuntu CI step fails the job when the sandbox kind is not bubblewrap; pushing the branch for CI awaits the owner's go-ahead.
Final: Ruling: should-fix minors are fixed in the same wave except Seatbelt job-creation/unix-socket escape routes and the control channel's single serial lock, which stay deferred for the owner to schedule — keeps the wave to items with a clear, bounded fix — cost if wrong: two hardening items wait.
Final: Declined-to-judge rulings: (1) a failing review does not block verification — stands; only passing reviews are counted, by design of the core; cost: a referee's "fail" has effect only through a reproduced defect. (2) a colluding checker author leaking held-out data through checker output — stands; the owner reviews the checker before freezing; cost: relies on that review. (3) reliance on Claude Code honouring requiresUserInteraction and sending agent_id — stands on the spikes; the session-layer conformance re-checks it. (4) resumed sessions reusing message IDs under a new transcript path — unknown; usage is information, not a rule. (5) the owner's own environment — theirs. (6) import_heldout following symlinks in its source — stands; owner-run on the owner's files. (7) performance on very large ledgers — no requirement. (8) a hard link from the project into the data directory — stands; needs an unsandboxed session, which the design excludes.
Final: fix wave committed 2c01314..0a05646 (20 commits, 796 passed / 10 skipped locally); branch pushed for CI with the owner's go-ahead.
Final: re-review of the fix wave (2c01314..0a05646): C1, C2, C4, I1-I9 and minor items 1-12 ADDRESSED (C1 re-probed: 200,000 raced calls, zero leaks); C3 NOT ADDRESSED (copy still follows a link that appears during registration: 96/300 and 69/300 raced registrations leaked); new Important breakage: an exec_path toolchain allowance (e.g. ~/.local/bin) overrides the data-directory denial in both sandbox forms.
Final: CI first run (46296145252): both sandboxes execute for real. macOS 804 passed / 1 failed / 1 skipped; Ubuntu 802 passed / 3 failed / 1 skipped. Failures: bubblewrap cannot see a toolchain under home reached through a symlink (real bug); test_interpreter_is_found_only_on_the_given_directories asserts a specific message (both runners); test_candidate_dir_is_clean does not expect bwrap's PWD.
Final: Ruling: a second, narrow fix pass is dispatched for C3, the sandbox denial order and the CI failures, although the process allows one fix wave — both open items let an agent-written program or pack read the data directory, the owner is about to install this, and CI failures are new evidence no review had; parking them would hand the owner a known leak — cost if wrong: one more fix dispatch and re-review.
Final: minor (deferred): kind() probes a trivial profile, not the generated one (CI now shows the real profile runs).
Final: minor (deferred): I4 residuals — an instance removed then re-added with other parameters counts as new; [review] required/reproduce and pack files read through {pack} are not compared.
Final: minor (deferred): transcript_locks and counted maps in app.py grow without bound.
Final: minor (deferred): the hook's transcript path is opened with no check; a FIFO there blocks a worker thread.
Final: minor (deferred): resolve_input returns the bytes of a hard link in the project to a data-directory file (needs the sandbox to permit link() on an unreadable file; untested).
Final: note: C4 residual on Linux — under a PID namespace or subreaper an orphan reparented between root and Claude that runs the Claude binary could bind before the real Claude; not verifiable here.
Final: second pass committed 0a05646..675fdc8 (C3 descriptor-walk copy shared via arf/nofollow.py; hidden denials after toolchain allowances; bwrap recreates toolchain symlinks; two tests assert behaviour). 808 passed / 11 skipped locally. Pushed for CI.
Final: note: setup now refuses --exec-path ~/.local/bin with the default data directory (its toolchain root ~/.local contains ~/.local/share/arf); USING.md says what to name instead.
Final: minor (deferred): the pack copy opens the pack directory without following a link, but its parent directories are followed; a swap of the project's `packs` directory itself is not covered (a swapped-in tree must still hold a valid pack.toml to register).
Final: CI run 46298200099 on 675fdc8: success on both runners, 818 passed / 1 skipped each; Seatbelt and bubblewrap sandboxes, Linux identity paths and Cyoda all executed.
Final: second-pass re-review: A-E all ADDRESSED, no new Critical/Important (pack flip probe: 1,200 raced registrations, zero leaks; resolve_input re-probed, unchanged). Reviewer: ready for the owner to install, subject to CI — and CI is green.
Final: minor (deferred): sandbox._links can emit a symlink at a path through an earlier link when two exec_path entries share a link (hand-edited config only; every check then errors, nothing disclosed).
Final: minor (deferred): a raced swap of the project's `packs` directory can make the server register another already-valid pack the owner can read (no bytes reach the agent directly; low residual risk).
Final: minor (deferred): Path.resolve() on a symlink loop in exec_path raises RuntimeError; copy_tree recursion depth on very deep trees.
Tasks 1-13 and the final review are closed. Task 14 (owner at the keyboard) is next.

## Task 14 (owner at the keyboard) — findings from the first real session (pequalnp, session b6d9fd2d, Claude Code 2.1.332, bypassPermissions via the owner's Safehouse wrapper, store cyoda, sandbox seatbelt)
Task 14: owner's sandbox initially allowed WRITES to the installed code (~/.local/share/uv/tools/arf-ledger) and its Python (~/.pyenv/versions/3.12.2); owner added project-level deny rules; verified refused. Data directory unreadable from the start.
Task 14: /arf:status worked: session registered, store cyoda, sandbox seatbelt, toy-pack registered.
Task 14: conformance on toy-pack: cases 1-5 and 7 PASS; case 6 printed FAIL only because `ls <data>/heldout` got "No such file" under a denied directory (nothing leaked) — the case's rule needs rewording.
Task 14: CRITICAL FINDING: in the owner's interactive session in bypassPermissions mode, start_run, freeze_checker and accept_result ran with NO Claude Code prompt (transcript: call -> result in 2-8 s with no permission step; owner confirms seeing none). The ledger records them as human_owner. Headless still denies (case 7). The human-gate spike saw a prompt interactively in bypass mode, but with a stdio MCP server and no hook matching the gated tool; the built system uses an HTTP MCP server and a PreToolUse HTTP hook matching every ledger tool. Cause not yet established. The conformance suite never tested an interactive bypass-mode owner call.
Task 14: finding: the freeze prompt gives the owner only draft IDs and hashes — nothing to choose on. Coordinator instructions (run and conformance skills) must present each draft, the differences, what was tested, the pack's review checklist and a recommendation.
Task 14: finding: check summary polluted by interpreter stderr ("python3: error: couldn't create cache file ..." from the /usr/bin/python3 shim under the sandbox), so the summary is text, not the parsed JSON; verdict unaffected.
Task 14: finding: toy pack smoke instance i2 has beat = "5 ; rm" (a test fixture for argv handling), which every real checker rejects; it should not be in a tier a person runs.
