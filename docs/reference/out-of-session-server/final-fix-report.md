# Final fix wave: report

Branch `plugin-runtime`, base `2c01314`. Every finding in `final-findings.md` is fixed in this wave except where a section below says otherwise. Nothing listed as deferred was touched.

## Summary

- Full suite before the wave: 681 passed, 7 skipped.
- Full suite after the wave: 796 passed, 10 skipped.
- Tests skipped here: the (S) tests, because a sandboxed process cannot start `sandbox-exec` (`arf.sandbox.kind()` is `none`). The Seatbelt profile and the bubblewrap arguments are unit-tested as text only. Nothing that runs a program inside a sandbox was executed in this environment.
- (C) tests ran, on `cyoda` 0.9.1.

How RED was obtained: each finding's tests were written first and run against the code as it stood. Where a new test could only fail on a missing name or parameter (a signature change), the reviewer's probe was also run by hand against the old code, and that output is quoted.

## Concerns and interpretations (read these first)

1. **I2, toolchains under the home directory.** The ruling allows "the `exec_path` directories and their real paths". A Python in such a directory cannot start with only its `bin` readable: it needs `lib` beside it. So for an `exec_path` directory under the home directory I allow the directory as named, its real path, and, when the real directory is named `bin`, its parent (the installation). This is wider than the ruling's words and is what makes its own example (a pyenv Python) work. It is stated in `docs/USING.md`. A virtualenv needs both its own `bin` and the `bin` of the Python it was made from on `exec_path`; the test helpers do that.
2. **Nothing sandboxed was run.** The home-directory denial, the signal denial, `TMPDIR`, and the positive controls are in (S) tests that are skipped here. The first CI run on Linux and macOS is their first execution. The profile text and bwrap arguments are covered by unit tests. Risk: a path a checker's interpreter needs under the runner's home directory that the rules do not allow would show as (S) failures in CI, not here.
3. **C2, order of `--exec-path` directories.** The ruling says the default is "extended by" `--exec-path`. I put the given directories ahead of the system ones, so that a toolchain the owner names is the one found. `arf setup` without the option keeps what is recorded.
4. **C4, when setup resolves `claude`.** `--session-executable` sets the record; otherwise a recorded value is kept; otherwise `claude` on `PATH` is resolved. So a second `arf setup` does not overwrite an explicit record. The server reads `session_executable` from `config.toml` at each `register_session`, so a new record applies without a restart.
   Beyond the ruling: when the `claude` on `PATH` is a script (`#!`), setup stops and asks for `--session-executable`, because the session's process then runs an interpreter and the script's directory would never match. This is the "can determine none" case made detectable.
5. **C4, "strictly between".** I read the rule as: the process runs the session's executable, and no process above it, up to and including the registered root, does. Including the root is what refuses a second session started inside the first when the session command is `claude` itself (the root is then Claude). A process whose nearest registered root is already bound is refused.
6. **I5, existing Cyoda instances.** `Attempt.json` gained two transitions. A provisioned instance gets them when `arf setup` runs with the server stopped (setup imports workflows; it leaves a running server's instance alone). Until then the ledger is right (the event is stored) and the Attempt's Cyoda entity is counted as behind after such a transition. `docs/USING.md` says to stop the server and run setup again after installing a new version.
7. **I8, which Usage records rebuild the seen set.** The set is per transcript, so it is rebuilt from every Usage record that names the transcript, not only those of one run. A session that moved to another run mid-transcript is then still counted once.
8. **I8, a refused usage record.** `record_usage` raising `GuardError` or `LedgerHalted` is logged and the report answers 200; the messages are not marked counted. Before, the exception reset the hook's connection. This was needed to test "mark only after success".
9. **I1, when the bearer token is sent.** The ruling asks for the check before credentials are sent to renew a token. I also check, before every request, that the instance's process is alive (a cheap check, no `lsof`), so the bearer token is not sent to a foreign listener either. The port-ownership check (`lsof` on macOS) runs only before a renewal.
10. **I1 follow-up commit.** `ab2f3aa` fixes a regression of `44f07ca` that the focused tests missed and the next wider run caught: a `CyodaInstance` object that does not itself run Cyoda (the owner-side test helper, and the conformance helper) now verifies the recorded process.
11. **M10, second signal.** The end-to-end tests with repeated signals passed on the old code too (the race is narrow). The deterministic RED is the unit test of the signal handler.
12. **File sizes.** `launcher.py` and `test_launcher.py` grew (setup options, adoption prompt, start-up wait). I did not split them.
13. **Not done:** nothing in the findings file was left out. I7 is the workflow change only; CI itself was not run.

## Critical

### C1. Path check and read are one lookup
- Changed: `server/arf/tools.py`. `resolve_input` finds the path's components below the project root by name, then walks from a descriptor on the root: each directory is opened with `O_NOFOLLOW | O_DIRECTORY` from the one before, the file with `O_NOFOLLOW | O_NONBLOCK`, `fstat` must say regular file, and the bytes are read from that descriptor. Each opened directory is compared by device and inode with the data directory. Every failure is a `GuardError`.
- Tests: `server/tests/test_resolve_input.py` (new, 12 cases incl. a 4,000-call race against a subprocess that swaps a directory and a symlink); `http/test_gate.py::test_symlink_into_the_data_directory_is_refused` asserts the new refusal.
- RED: `pytest server/tests/test_resolve_input.py` → 8 failed, 4 passed. Race: `assert {b'project', b'secret'} <= {b'project'}`. Also: symlinked directory and file read; FIFO read still waiting after 5 s; NUL and lone surrogate raised `ValueError`; a directory raised `IsADirectoryError`.
- GREEN: `test_resolve_input.py` and `http/test_gate.py` → 31 passed.

### C2. Programs are not found on the inherited PATH
- Changed: `sandbox.py` (`/usr/bin/sandbox-exec`; `bwrap` in `/usr/bin`, `/bin`; probe command `/usr/bin/true` or `/bin/true`; `DEFAULT_EXEC_PATH`; `environment()`), `verifier.py`, `selftest.py`, `crosscheck.py` (an `exec_path` parameter), `service.py` (`LedgerService(exec_path=...)`), `config.py` (`exec_path`), `serverd.py` (passes it, logs it), `launcher.py` (`arf setup --exec-path DIR`, prints "Programs from:" and the sandbox sentence), `docs/USING.md`, design sections 3 and 7.
- Tests: `test_verifier.py` (planted `python3` on the launching PATH; interpreter found only on given directories), `test_sandbox.py::test_nothing_is_looked_up_on_path`, `test_config.py`, `test_launcher.py::test_setup_records_the_directories_programs_are_found_on`, `test_serverd.py::test_checks_find_programs_on_the_configured_directories` (a running `arf-server`). Helpers: `helpers.EXEC_PATH`, `helpers.server_config`.
- RED: probe on the old code, planted `python3` first on PATH: `RED verdict: accepted 1 b'{"verdict": "better", "score": 1}\n'` for the candidate `this is not an integer at all`; `sandbox._executable("seatbelt")` → `<planted dir>/sandbox-exec`. `test_config.py` → 5 failed. The server test failed with the `serverd.py` change withheld (`configured-interpreter` not in the output).
- GREEN: those files pass; full suite after C4 → 726 passed, 7 skipped.

### C3. No symbolic link in a pack
- Changed: `pack.py` (`symbolic_links`, `refuse_symbolic_links`; `tree_hash` raises `PackError`), `registry.py` (source checked, copied with `symlinks=True`, copy checked again; a pack directory that is a link refused), `launcher.py` (sends the path unresolved; a `packs` directory that is a link registers nothing), docs.
- Tests: `test_registry.py` (4 new, the reviewer's pack among them), `test_launcher.py` (2 new).
- RED: `test_registry.py` → 4 failed (`DID NOT RAISE`, secret bytes in the copy). GREEN: 40 passed in the registry, pack and launcher selection.

### C4. Only the session's Claude process binds
- Changed: `identity.py` (`Session.executables`, `register(root_pid, project, executables)`, the binding rule in `session_for`), `config.py` (`session_executable`), `serverd.py` (`register_session` reads it from `config.toml`, refuses when empty), `launcher.py` (`arf setup --session-executable PATH`, resolution of `claude`, "Session program:" in the output, `arf` refuses without a record; a `claude` that is a script is not taken), docs (USING; design Identity and Setup).
- Tests: `test_identity.py` (planted hook, MCP server, shell, wrapper and root refused before and after binding, then Claude binds; a Claude under a Claude; a root that is Claude; prefix matching by path components and by real path; a real child process), `test_launcher.py` (setup resolves, names, fails; a `curl` child that calls first gets 403 and the session then binds; the session below a `sh` wrapper; no session without a record), `test_serverd.py::test_a_session_is_not_registered_without_a_session_executable`. Helpers: `helpers.SESSION_EXECUTABLE` is the test interpreter's executable file.
- RED: probe on the old code: `RED: planted hook binds: 105 ; claude then: None`. (The new unit tests failed on the old signature.)
- GREEN: `test_identity.py` 31 passed; full suite 726 passed, 7 skipped.

## Important

### I1. Nothing is sent once Cyoda's process is gone
- Changed: `cyoda/client.py` (`CyodaUnavailable`; `serving` check before every request and, with port ownership, before a renewal), `cyoda/instance.py` (`serving()`; `client()` passes it), `cyoda/ledger.py` (halts with "Cyoda is not running … `arf reopen` starts Cyoda again"), `sandbox.py` (`(deny signal (target others))`), docs.
- Tests: `cyoda/test_foreign_listener.py` (new: listener on the port after the process is killed receives no request; ledger halts; reopens after restart; no renewal unless the process holds the port), `test_serverd.py::test_cyoda_killed_under_the_server_halts_the_ledger_until_reopened`, `test_sandbox.py::test_seatbelt_profile_rules_in_order`.
- RED: probe test against the old code → `arf.cyoda.client.CyodaError: cyoda answered 401` (bearer then Basic were sent, no halt). Profile test failed before the line was added.
- GREEN: 2 + 1 passed; sandbox and cyoda directories 61 passed, 6 skipped.

### I2. Home directory unreadable in the sandbox
- Changed: `sandbox.py` (`seatbelt_profile` and `bubblewrap_options` take `exec_path` and `home`; home denied, toolchains and given paths allowed, lookups for the directories on the way), `verifier.py`, `selftest.py` (pass `exec_path` to `wrap`), docs (what a checker can read).
- Tests: `test_sandbox.py`: profile text, bwrap arguments, `wrap` passing both through; (S) `test_home_directory_is_unreadable_and_the_program_still_runs`, `test_toolchain_under_the_home_directory_is_readable_when_on_exec_path`.
- RED: 4 failed (no such parameters, no home rule). GREEN: 39 passed, 9 skipped. The (S) tests did not run here.

### I3. A shipped checker is frozen only on the owner's answer
- Changed: `service.py` (`shipped_checker`, `adopt_shipped_checker` with self-test in the sandbox and guards before drafts), `ledger/eventstore.py` and `interface.py` (`check_freeze`, used by `freeze_checker`), `serverd.py` (`register_pack` replies `shipped_checker`; `adopt_checker` operation), `launcher.py` (the question, no terminal, `arf pack add --adopt-checker`), docs.
- Tests: `service/test_copies.py` (6), `test_serverd.py::test_a_shipped_checker_is_frozen_only_by_adopt_checker`, `test_launcher.py` (4: no terminal; y / n / empty on a pty; `--adopt-checker`; failing fixtures).
- RED: `test_copies.py` → 6 failed; a lenient checker was adopted (`DID NOT RAISE`), and a refused freeze left two drafts (`export() != before`).
- GREEN: service, rules, serverd, launcher, ledger → all passed.

### I4. A change to what a frozen checker decides is refused
- Changed: `registry.py` (`register(..., check=)`), `service.py` (`frozen_pack_changes`), `serverd.py`, docs.
- Tests: `service/test_copies.py` (7 parametrized refusals; new version; no frozen checker; other changes accepted), `test_serverd.py::test_a_change_to_what_a_frozen_checker_decides_is_refused`.
- RED: 10 failed (no `check`; the existing behaviour registered such a change). GREEN: 249 passed in the selection.

### I5. A reproduced defect after verification
- Changed: `ledger/guards.py` (accept guard; `verified → open`, `verified → refuted`), `cyoda/definitions/workflows/Attempt.json`, `service.py` (`assign_revision`), `tools.py` (descriptions), run skill, `docs/BRIEF.md`, design section 4.
- Tests: `ledger/test_workflow.py` (5, on both stores), `service/test_reviews.py` (3).
- RED: 7 failed (`DID NOT RAISE` on accept; `no transition verified -> open`). GREEN: service, ledger, cyoda, http → 315 passed (the workflow-equals-guards test among them).

### I6. Setup installs the current sources
- Changed: `bin/arf-setup` (`--reinstall-package arf-ledger`), `launcher.py` (setup says a server is still running), docs.
- Verified by hand with uv 0.11.0 in a scratch tool directory: after a source change, `uv tool install --force` left the installed file without it (0 matches), and with `--reinstall-package arf-ledger` it had it (1 match).
- Tests: `test_launcher.py::test_setup_script_is_posix_and_installs_from_its_own_root`, `::test_setup_says_when_a_server_is_still_running`. RED: 2 failed. GREEN: 2 passed.

### I7. CI fails without bubblewrap
- Changed: `.github/workflows/ci.yml`. Test: `test_plugin_files.py::test_ci_fails_when_the_linux_sandbox_is_not_bubblewrap`. Not run in CI from here.

### I8. Usage counted once across a restart
- Changed: `app.py` (per-transcript lock; set rebuilt from the ledger; set updated after the record), `service.py` (`record_usage(message_ids, transcript)`, `counted_messages`), docs.
- Tests: `test_serverd.py::test_usage_is_counted_once_across_a_server_restart`, `http/test_gate.py` (not marked when not recorded; one transcript does not hold up another).
- RED: 3 failed (usage doubled after restart; nothing recorded on the retry; the second report timed out behind the first). GREEN: all passed.

### I9. Branch checker limitation
- No code change. Stated in `docs/USING.md` ("Branch targets") and design section 6.

## Minor

- **M1** conformance skill: prompt before the options, with the reason. **M2** status skill: store and sandbox reported; returns to the working run. **M3** run skill: model and effort. Tests: `test_plugin_files.py` (3). RED with the skill edits withheld: 3 failed. GREEN: 17 passed.
- **M4** design: setup finds `cyoda` and stops with the install command (also `docs/ledger-cyoda.md`); tool table completed; cross-check runs fixtures only. **M5** README status paragraph and next step. **M6** USING: pinned install only, and the version to check.
- **M7** `launcher.cyoda_version_warning`; setup prints it to standard error. Tests: 6 in `test_launcher.py`. RED: 6 failed. GREEN: 7 passed.
- **M8** `ledger/filestore.py`: temporary file, fsync, rename. Test: `ledger/test_eventstore.py::test_artifact_appears_under_its_address_only_whole`. RED: `DID NOT RAISE` (written in place). GREEN: passed.
- **M9** `TMPDIR` is the working directory (`sandbox.environment`, asserted in `test_verifier.py::test_candidate_dir_is_clean` and an (S) test); only the working directory is writable (`test_only_the_working_directory_is_writable`; confirmed, no code change needed); positive controls added to `test_network_is_denied`, `test_checker_cannot_read_the_ledger` and the conformance data-directory case. The (S) parts did not run here.
- **M10** `serverd.py`: `close_store` inside `quiesced()`; signals ignored once shutdown begins. `launcher.py`: SIGHUP and SIGQUIT forwarded; the server's standard error goes to `server.err`. `control.py`: the accept loop logs and continues. Tests: 5 in `test_serverd.py`, 3 in `test_launcher.py`. RED: 7 failed, plus the handler unit test (`_terminate` still installed). The two repeated-signal end-to-end tests passed before and after.
- **M11** `service.query(actor, kind, fields, filters)`; the tool passes `filters` through. Tests: `http/test_tools.py::test_query_filters_artifacts_by_their_kind`, `service/test_runs_and_workers.py`. RED: `ToolError: query cannot filter on kind`. GREEN: passed.
- **M12** `launcher.ensure_server` waits while the server process lives, with a notice after `START_NOTICE` (5 s). Tests: 2 in `test_launcher.py`. RED: failed (fixed 30 s limit, no notice). GREEN: passed.

## Self-review

- Read the whole diff against the findings file: each ruling has code and a test, or a note above.
- Fixed after review: the test session executable is the interpreter's file, not its directory (a directory of `/usr/bin` on a CI runner would have matched `curl` and `sh`); one over-long docstring line; one over-long import.
- Documentation and comments describe the state as it stands.

## Full suite and processes

- Command: `uv run --project server pytest -q` on the final commit `0a05646`.
- Result: **796 passed, 10 skipped in 342 s.** Before the wave: 681 passed, 7 skipped.
- The 10 skipped: 9 (S) tests in `test_sandbox.py` and 1 (S) conformance case, because no execution sandbox can start inside this sandbox. No (C) test was skipped.
- `/usr/sbin/lsof -w -nP -iTCP -sTCP:LISTEN` after the run shows no `cyoda` listener and no server of this wave. Seven Python listeners on ports 24224 and 24282 to 24288 remain: they run the framework Python 3.13, not the tests' Python 3.12, were started between 9 and 29 November before this wave's tests, and are not mine, so I left them alone. `~/.local/share/arf` was not touched; every test used a temporary data directory.
- Working tree clean (only the untracked `.serena/`, which is not mine).

## Commits

```
938c6c3 Read a tool's path once, from the project's root, never through a symbolic link, and answer every unreadable path with a tool error
d4c995c Find the sandbox programs by absolute path and a checker's programs on the directories arf setup records as exec_path, never on the PATH the server was started with
5e6f547 Refuse a pack that holds a symbolic link or whose directory is one, in the copy and in the hash, and never copy a link's target
46da645 Bind as the session only the process that runs the session's executable with no such process above it, and record where that executable lies in arf setup
44f07ca Send Cyoda's port nothing once the Cyoda process is gone, halt the ledger naming the cause, and deny sandboxed programs signals to other processes
3ac33e0 Deny sandboxed programs reads of the owner's home directory except the toolchains exec_path names, and give the sandbox tests a control that shows the program ran
ab2f3aa Check the recorded Cyoda process when the client's instance object does not run it itself
8f8547e Freeze a pack's shipped checker only on the owner's answer, after it passes the pack's fixtures and the freeze guards, through the control operation adopt_checker
8ac3768 Refuse a pack change that alters what a frozen checker decides, and tell the owner to raise the target version
31a0f05 Stop acceptance of a verified attempt with a reproduced defect, and let it be refuted or reopened for revision
6452b87 Build the install from the sources as they are when bin/arf-setup runs again, and say in arf setup when a server is still running the earlier one
10f8266 Fail the Ubuntu CI job when the execution sandbox is not bubblewrap
0b65ef3 Keep the counted message IDs in each Usage record, so usage is counted once across a server restart, and read a transcript without holding up other reports
ec12e66 State that a branch checker is frozen only when it also passes the pack's fixtures
51db837 Correct the conformance command, the status and run skills, and the design, README and guide text that had drifted from the code
3d84866 Warn in arf setup when the cyoda found is not version 0.9.1
9953b8e Write an artifact beside its address and move it there in one step
32f6589 Take query filters as a mapping, so a record's own kind field can be filtered on
b21201e Close the store once no ledger call runs, ignore signals during shutdown, forward SIGHUP and SIGQUIT to the session, keep the control channel accepting, keep the server's standard error, and wait for a starting server while it lives
0a05646 Name the test session's executable by its file, and ask for the session executable when the claude on PATH is a script
```


# Second pass

Five items from the re-review and the first CI run. Commits `100dde1` (A), `ab9f32a` (B and C), `675fdc8` (D and E).

What could not be run here, as before: anything inside a real sandbox. B's and C's (S) tests and the real-mechanism side of D and E run first in CI. C in particular is verified only as an argument list.

## Second pass: A. C3, a link that appears during registration

- Changed: new `server/arf/nofollow.py` (standard library only) holds the no-follow walk: `open_directory`, `open_entry` (`O_NOFOLLOW`, `O_NONBLOCK` or `O_DIRECTORY`, from the parent's descriptor), `read_regular` (`fstat`, read from the descriptor) and `copy_tree`. `tools.py` reads a tool's path with it, and `registry.py` copies a pack with it in place of `shutil.copytree`. `copy_tree` opens each entry once from its directory's descriptor, decides file or directory from `fstat` of what it opened, and reads from that descriptor. It returns a problem for every link, every entry that is neither file nor directory, and every entry it could not read; the registry raises them as one `PackError`. Only the staged copy is validated and hashed. The copy keeps each file's executable bit.
- Tests: `test_registry.py::test_entry_swapped_for_a_link_during_registration_is_never_copied[file|directory]` (150 registrations each while a subprocess flips the entry between real and a link into the data directory; no copy holds the secret bytes; nothing but `PackError` is raised), `::test_a_named_pipe_in_a_pack_is_refused_without_waiting`, `::test_copy_keeps_which_files_are_executable`, and the existing static cases.
- RED: 3 failed. File flip: a registered copy `…/toy-pack/3e93f2…/extra/notes.txt` held the secret. Directory flip: 67 of 150 calls raised `shutil.Error`. The pipe raised `shutil.Error`.
- GREEN: `test_registry.py`, `test_resolve_input.py`, `test_pack.py`, `http/test_gate.py` → 62 passed; registry, launcher, serverd, service → 210 passed.
- Not covered: a link swapped into the path above the pack directory (for example the project's `packs` directory itself, between the launcher's check and the server's open). The pack directory is opened `O_NOFOLLOW`; its parents are followed, as they are for the owner's own path.

## Second pass: B. A toolchain allowance no longer overrides the hidden denial

- Changed: `sandbox.py`. Seatbelt: deny home, allow toolchains, then deny hidden, then allow the given paths and the working directory with their lookups. Bubblewrap: tmpfs over home, toolchain binds, then tmpfs over each hidden directory, then the given binds. `launcher.py`: `arf setup` refuses an `exec_path` directory when what it makes readable under home contains the data directory or lies in it (`sandbox.toolchain_paths`); the check covers recorded directories too. Docs: USING (with the consequence that `~/.local/bin` cannot be used with the default data directory, and what to name instead), design section 7.
- Tests: `test_sandbox.py::test_seatbelt_hidden_denial_follows_a_toolchain_allowance_that_contains_it`, `::test_bubblewrap_hides_the_data_directory_after_a_toolchain_bind_that_contains_it`, (S) `::test_hidden_file_is_unreadable_though_a_toolchain_allowance_covers_it` (with the toolchain file and the given file read as controls), `test_launcher.py::test_setup_refuses_program_directories_that_would_open_the_data_directory`.
- RED: the two text tests and the setup test failed (allow of `.local` after the deny of the data directory; bind of `.local` after its tmpfs; setup exit 0). GREEN: sandbox and setup selection → 37 passed, 10 skipped. The (S) test did not run here.
- Interpretation: a `bin` directory directly under home allows only itself, not the whole home directory (as before), so it is not refused.

## Second pass: C. Bubblewrap, a toolchain named through a link

- Changed: `sandbox.py`. `_links` finds the symbolic links under home through which an `exec_path` directory is named, following a chain of links. `bubblewrap_options` emits `--symlink <target> <link>` for each after the tmpfs over home, and binds toolchains only at real paths, never at a path through a link (which would have put a directory where the link belongs, the cause of the CI failure).
- Tests: `test_sandbox.py::test_bubblewrap_recreates_the_link_a_toolchain_is_reached_through`, `::test_bubblewrap_recreates_a_chain_of_links`; the existing bwrap home test asserts the real-path binds.
- RED: both failed (no `--symlink`; a bind at `…/current/bin`). GREEN: passed. The (S) test that failed on Ubuntu, `test_toolchain_under_the_home_directory_is_readable_when_on_exec_path`, cannot run here; CI decides.
- Assumption to check in CI: `bwrap --symlink` creates the link's missing parent directories in the tmpfs, as its other operations do.

## Second pass: D. A missing interpreter, by behaviour

- Changed: `test_verifier.py::test_interpreter_found_nowhere_is_an_error[False|True]`: verdict `error`, no score, no checker output, `python3` named, and "could not start the checker" or "No such file or directory". The second parameter runs under `/usr/bin/env` as a stand-in for a mechanism that starts and reports the failure itself. No code change.
- RED: CI (macOS `sandbox-exec: execvp() of 'python3' failed`, Ubuntu `bwrap: execvp python3`). Locally, under the stand-in, the old assertion is false: output `b'env: python3: No such file or directory\n'`, verdict `error`. GREEN: passed.

## Second pass: E. The checker's environment

- Decision: the code is right. The server passes `PATH` and `TMPDIR` only; a `PWD` naming the working directory, added by the mechanism, is acceptable. `sandbox.environment`'s docstring says so.
- Changed: `test_verifier.py::test_candidate_dir_is_clean[False|True]`: the variables are within `PATH`, `TMPDIR`, `PWD`; `PATH` is the configured one; `TMPDIR` and any `PWD` are the working directory; a marker variable and `HOME` from the test's environment are absent. The second parameter sets `PWD` through `/usr/bin/env`, as bubblewrap does.
- RED: CI on Ubuntu (`PWD` present). GREEN: passed.

## Second pass: full suite and processes

- Command: `uv run --project server pytest -q` on `675fdc8`, the last commit. The three commits were made on focused runs and the full suite ran after the last one; it needed no further change.
- Result: **808 passed, 11 skipped in 357 s** (796 passed, 10 skipped after the first pass). The 11 skipped are all (S): 10 in `test_sandbox.py`, 1 conformance case.
- `/usr/sbin/lsof -w -nP -iTCP -sTCP:LISTEN`: no `cyoda` listener and no server of this wave. The same seven Python 3.13 listeners on ports 24224 and 24282 to 24288 as before remain; they predate the wave and are not mine.
- Working tree clean apart from the untracked `.serena/`.

