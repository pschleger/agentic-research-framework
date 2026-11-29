# Final whole-branch review: findings to fix (one fix wave)

Range reviewed: 355c695..2c01314. Verdict: merge with fixes; not yet ready for the owner to install. Each finding below gives what the reviewer found (with what was actually run), and the controller's ruling on how to fix it where a choice was open. Fix every item test-first: write the failing test from the reviewer's probe, see it fail, then fix.

The adversary throughout: an agent with a shell inside the session's sandbox. It cannot read or write the data directory or the installed code; it can write the project directory and its own Claude configuration, start processes, and make any HTTP request to localhost.

## Critical

### C1. The path check and the read are separate lookups, so the server reads data-directory files for an agent
- Where: `server/arf/tools.py:79-90` (`resolve_input`).
- What: the path is resolved and checked, then `read_bytes()` walks the path again. An agent swaps a directory in the project for a symlink into the data directory between the two.
- Ran: a subprocess flipped `project/d` between a real directory and a symlink to `<data>/cyoda`. Of 49,025 calls, 11,280 (23%) returned the data-directory file's bytes. `path.resolve()` also raised an uncaught `FileNotFoundError` 181 times, reaching the caller as a JSON-RPC internal error.
- Why: `submit_candidate`, `close_route` and `submit_checker` store the bytes and `open_output` hands them back, so an agent gets `cyoda/client.json`, `signing.pem`, held-out data or peer review evidence.
- Fix: open once and check what was opened. Walk from a descriptor on the project root, opening each component with `O_NOFOLLOW` (directories with `O_DIRECTORY`), open the final file `O_NONBLOCK | O_NOFOLLOW`, require a regular file by `fstat`, then read from that descriptor. A symlink anywhere in the path inside the project is refused. Every failure (missing file, NUL in the path, a FIFO, a directory, a symlink) is a `GuardError` tool error, never an internal error. This also closes two deferred items: a FIFO in the project blocking a worker thread forever, and a NUL path giving an internal error.
- Test: the reviewer's race as a deterministic test where possible (a symlinked component is refused; a FIFO is refused without blocking; NUL is a tool error), plus a bounded race test that flips a directory and a symlink in another thread for a fixed number of calls and asserts no call ever returns data-directory bytes.

### C2. The checker's interpreter and `sandbox-exec` are found on the PATH the server inherited from the first `arf`
- Where: `server/arf/verifier.py:47-48` (`minimal_environment`), `server/arf/sandbox.py:46-47,53` (`shutil.which` on every wrap).
- Ran: with a directory holding a fake `python3` ahead on PATH, `run_check` on the toy pack with the real frozen checker hash and the candidate `this is not an integer at all` returned verdict `accepted`, score 1. `sandbox._executable("seatbelt")` resolved to a planted `sandbox-exec`.
- Why: an owner who runs `arf` with a project virtualenv active, or any session-writable directory ahead of `/usr/bin`, gives every worker a forged pass; a planted `sandbox-exec` runs as the server outside every sandbox.
- Ruling and fix:
  - `sandbox-exec` is `/usr/bin/sandbox-exec`; `bwrap` is looked up only in `/usr/bin` and `/bin`; the probe's trivial command is an absolute path. Nothing in `arf.sandbox` uses `PATH`.
  - The PATH given to executed programs is never the launching shell's. `Config` gains `exec_path` (a list of directories). `arf setup` records it: default `["/usr/bin", "/bin", "/usr/sbin", "/sbin"]`, extended by `--exec-path DIR` (repeatable) for toolchains a pack's checker needs. `minimal_environment` takes that value from the service (a `LedgerService` constructor argument, defaulting to the system default so library use and tests work), and `arf-server` passes the configured one.
  - `arf setup` prints the `exec_path` directories together with the installed code, as places the session's sandbox must not be able to write.
  - Tests that relied on `python3` being found through the inherited PATH must keep working: the toy pack's command uses `python3`; make the test fixtures pass an `exec_path` that contains the directory of a real `python3` (resolve it once in the test helpers), and do the same for stand-in servers in tests.
- Test: the reviewer's probe (a planted `python3` first on the launching PATH does not change the verdict; a planted `sandbox-exec` is not used).

### C3. Registering a pack follows symlinks and copies their targets into the pack copy
- Where: `server/arf/registry.py:84` (`shutil.copytree`), `server/arf/pack.py:57-67` (`tree_hash`).
- Ran: a pack with `fixtures/notes.txt -> <data>/cyoda/client.json` and `extra -> <data>/heldout` registered cleanly; the copy held both as regular files with the secret contents.
- Why: the copy is readable by every checker draft, whose output returns to agents; a new pack is registered at the next `arf` with no question.
- Fix: refuse any symlink anywhere in a pack source, in both the copy and the hash, with a `PackError` naming the path. Copy with `symlinks=True`-style detection rather than following. Test with the reviewer's pack.

### C4. The first process in the launched tree to reach the server becomes the session, whatever it is
- Where: `server/arf/identity.py:338-364` (`session_for`).
- What: the design says the server accepts "the Claude process … with no other Claude process between them". The code binds any descendant and never looks at `ProcessInfo.path`. A process an agent plants in the project's or Claude's settings (a start-up hook, a stdio MCP server) runs in the launched tree at the next `arf` and can race Claude's own first connection; if it wins it is the session and can post its own reports, including as the owner.
- Ruling and fix: bind only the session's Claude process.
  - `Config` gains `session_executable`: a list of path prefixes. `arf setup` records it by resolving `claude` on the owner's PATH to its real path and taking that file's directory (for a native install, `~/.local/share/claude/versions`, so a Claude update still matches); `--session-executable PATH` (repeatable) sets it explicitly, for installs where Claude runs under another interpreter. Setup fails with a clear message when it can determine none.
  - `register_session` carries the list to the registry with the session (the server reads it from its config; the launcher does not send it).
  - `session_for` binds a process only when its executable's real path is under one of the prefixes, it is the registered root or descends from it, and no process strictly between it and the root (exclusive of itself) has an executable under those prefixes. Any other process in the tree is refused and binds nothing, before and after binding.
  - `arf setup` prints the recorded location among the code the session's sandbox must not be able to write.
  - Tests: stand-in sessions are Python scripts, so tests configure `session_executable` to the directory of the interpreter the stand-in runs under; the existing cases (a child process of the session is refused; a second session started inside the first is refused) must pass for the stated reason. New tests: a descendant with another executable that contacts the server first is refused and does not bind, and the real session process then binds; a process with a matching executable but with a matching ancestor is refused.
  - Update the design's Identity section and `docs/USING.md` only if their wording no longer matches; the design already states this property.

## Important

### I1. Nothing re-checks who holds Cyoda's port after start, and a 401 extracts the client secret
- Where: `server/arf/cyoda/client.py:101-120`.
- Ran: killed the instance's Cyoda, bound its HTTP port and answered 401; the next ledger write sent the bearer token, then `Authorization: Basic …` with the client secret, and the ledger did not halt.
- Fix: before the client sends credentials to renew a token (and when a request fails in a way that would trigger renewal), confirm through a check supplied by the instance that the Cyoda child is alive and owns the listening port; if not, raise without sending anything and let the ledger halt with a message naming the cause (`arf reopen` restarts Cyoda). Also add `(deny signal (target others))` to the Seatbelt profile so a sandboxed program cannot kill Cyoda or the server, and the bubblewrap form already has its own PID namespace.
- Test: the reviewer's probe (a foreign listener on the port after the child dies receives no credentials; the ledger halts).

### I2. The execution sandbox lets agent-written programs read any file the owner can, outside the data directory
- Where: `server/arf/sandbox.py:91-99` (`(allow default)`, one read denial).
- Ruling and fix: the design's section 7 says the profile "allows reads of the system, runtime and toolchain paths a checker needs". Deny reads under the owner's home directory, except: the working directory, the paths given as readable, and the `exec_path` directories and their real paths (toolchains installed under home, such as a pyenv Python). Apply the same in the bubblewrap form (an empty tmpfs over the home directory with the allowed paths bound back). Unit-test the profile text and the bwrap arguments; add (S) tests that a program cannot read a file under a stand-in home directory and can still run. State in `docs/USING.md` what a checker can read.

### I3. A pack's shipped checker is frozen with no question to the owner
- Where: `server/arf/launcher.py:201-227,244-247`, `server/arf/service.py:194-222`.
- What: a new pack under `packs/` is registered silently, and a manifest with `sha256`, `authors` and a matching file is adopted with one printed line; no self-test runs. `/arf:pack` has agents write packs, so a pack written with a lenient checker would skip the two-author process and the freeze click.
- Ruling and fix: registering a pack and adopting its shipped checker are separate steps. `register_pack` never adopts by itself; its reply says whether the pack ships a checker that could be adopted (`shipped_checker: {"sha256", "authors"}` or null). The launcher (and `arf pack add`) then asks at the terminal, `Freeze the checker shipped with pack <name> (sha256 <first 12>, authors <list>)? [y/N]`, and only on `y` sends a new control operation `adopt_checker` (`{"op": "adopt_checker", "pack"}`), which runs the pack's fixtures against the shipped checker in the execution sandbox and refuses if any fails, checks the freeze guards before writing any draft (so a refusal leaves no orphan drafts — this closes the deferred Task 1 item), and then freezes. When standard input is not a terminal nothing is adopted and the launcher says so. `arf pack add --adopt-checker` answers yes non-interactively for the owner's own scripts.
- Tests: no adoption without the answer; a failing self-test refuses adoption; a refused freeze leaves no drafts.

### I4. An accepted pack change keeps the frozen checker while changing what its exit codes mean
- Where: `server/arf/service.py:607-615,626-632`.
- What: the exit-code map, score field and instance parameters come from the run's pack copy; the Checker record binds none of them. The change prompt shows file names only.
- Ruling and fix: the design says changing a checker means a new target version. When a pack is re-registered with changes, and the scoring target for the manifest's `[target] version` already has a frozen checker, refuse the registration if the `[checker]` table (command, exit codes, score field, path), the `[target]` table, the `[score]` table, or any instance's parameters differ from the registered copy; the message tells the owner to raise `[target] version`. Other changes (fixtures, spec text, new instances, new tiers) are accepted as before after the owner's answer. Test both.

### I5. A reproduced defect filed after verification does not stop acceptance
- Where: `server/arf/ledger/guards.py:115-119`.
- Ruling and fix: the accept guard (`verified -> accepted`) also requires no reproduced defect on the current revision. So that such an attempt can leave `verified`, add two transitions with the same guards as their `in_review` counterparts: `verified -> refuted` (coordinator, reproduced defect) and `verified -> open` (service, reproduced defect, used by `assign_revision`). Update `guards.TRANSITIONS`, `server/arf/cyoda/definitions/workflows/Attempt.json` (the test requires them to be equal), `close_attempt` and `assign_revision` in the service, the run skill's description of `close_attempt`, and the brief's and design's transition tables if they list transitions. Tests at the ledger and service level.

### I6. Re-running `bin/arf-setup` installs stale code
- Where: `bin/arf-setup:7`.
- Ran: with uv 0.11.0, installed, changed a source file, ran `uv tool install --force` again; the installed file did not have the change. `--reinstall-package arf-ledger` picked it up.
- Fix: add the reinstall flag (verify the flag that works with the installed uv), and have `arf setup` say when a server is still running, since it keeps running the previous install until `arf stop`. Test the script's arguments with the stub `uv`.

### I7. The execution sandbox, the Linux identity code and the CI workflow have never run
- Fix in this wave: make the Ubuntu step that reports the sandbox kind fail the job when it is not `bubblewrap` (it currently warns). The controller will arrange the push for CI.

### I8. Usage is counted again after a server restart
- Where: `server/arf/app.py:63,141-153`.
- What: the set of counted message IDs lives only in memory; after a restart the next `Stop` report re-reads the whole transcript.
- Fix: store the counted message IDs in each Usage record (`message_ids`) and rebuild the per-transcript seen set from the ledger's Usage records for the run when first needed (also record the transcript path on the Usage record so the set can be rebuilt per transcript). In the same place, do not hold the lock during transcript I/O, and update the seen set only after `record_usage` succeeds (this closes the deferred Task 6 item). Test with a restart.

### I9. A branch target's checker must pass the scoring target's fixtures
- What: `submit_checker` self-tests every draft on the pack's fixtures, branch targets included, so a branch checker for a different statement cannot pass and cannot be frozen.
- Ruling: no code change in this wave; it needs a design decision from the owner. State the limitation as it stands in `docs/USING.md` (branch targets can be opened and attempts recorded, but a branch checker can be frozen only when it also passes the pack's fixtures) and in the design's section 6.

## Minor items to fix in this wave

1. `server/arf/plugin/skills/conformance/SKILL.md`: the command in case 7 puts the prompt right after `--allowedTools`, which is variadic and swallows it. Put the prompt before the flag or use `--allowedTools=<name>`.
2. `server/arf/plugin/skills/status/SKILL.md`: tell the coordinator to report the ledger store and sandbox kind from `status`; and after `/arf:status <other run>`, which re-attaches the session, to re-attach to the working run with `run_state`.
3. `server/arf/plugin/skills/run/SKILL.md`: each dispatch names the model and the effort (design section 8).
4. Design text that drifts from the code, corrected to describe things as they stand: setup finds the `cyoda` binary and stops with the install command when it is missing (design section 3 and `docs/ledger-cyoda.md` say "finds or installs"); the tool table in section 4 lacks `compare_checkers`, `assign_revision`, `open_output` and `status`; section 6 says both checkers are run "on the pack's fixtures and on generated inputs" though only fixtures are run.
5. `README.md` status paragraph: one garbled phrase ("its whole runs on both stores"), and it says the remaining conformance layers "are not built yet" though the report, sandbox and setup layer is; describe what exists.
6. `docs/USING.md`: the Homebrew install line does not pin 0.9.1; give the pinned install command only, or say the version to check.
7. `arf setup` checks the `cyoda` version it finds and warns when it is not 0.9.1.
8. `put_artifact` (`server/arf/ledger/filestore.py:28-34`) writes in place: write to a temporary file in the same directory, fsync, then rename, so a crash cannot leave a truncated file under a content address.
9. Sandbox: set `TMPDIR` to the working directory in sandboxed runs; make the registered pack copy read-only in the profile's terms (writes are already confined to the working directory under a sandbox — confirm and add the unit test); give `test_network_is_denied` and `test_checker_cannot_read_the_ledger` a positive control (the same program succeeding at something allowed in the same run), and give the conformance (S) data-directory case one too (a plain checker passing its fixtures in the same session).
10. Shutdown and control channel: close the store inside `LedgerService.quiesced()` so `stop` cannot cut a write in progress; ignore further signals once shutdown has begun, so a second signal cannot unlink `cyoda.pid` while Cyoda runs; handle SIGHUP and SIGQUIT in the launcher like SIGTERM (forward, then unregister and clean up); catch and log exceptions in the control accept loop and keep accepting; send the server's stderr to a file beside `server.log` instead of `/dev/null`.
11. `query` over HTTP cannot filter Artifacts by their `kind` field, because the filter name clashes with the tool's `kind` argument. Let filters be passed without the clash (the service's `query` takes the entity kind positionally and filters as a mapping).
12. The launcher's 30 s wait for the server to start is fixed, though start-up reads the whole event log; wait as long as the server process is alive and has not answered, printing a notice after a few seconds.

## Deferred (do not fix in this wave)
Everything the final reviewer listed under "can stay deferred" stays deferred, and so do these from its "should fix" list, which the controller is leaving for the owner to schedule: Seatbelt job-creation and unix-socket escape routes; the control channel's single serial lock.

## Constraints for the fix wave
- Follow the implementer contract at `.superpowers/sdd/2026-11-29-plugin-runtime/implementer-contract.md` (global constraints, environment, TDD, commit rules, no subagents).
- Several fixes change `Config` and what `arf setup` records (`exec_path`, `session_executable`); keep `config.toml` round-tripping, keep defaults that let existing tests run, and update `docs/USING.md` and the README wherever a command, flag or printed text changes. Documentation describes things as they stand: no change history.
- The Seatbelt profile and bubblewrap arguments cannot be executed in this environment; unit-test their text, keep the (S) tests runnable in CI, and say in the report what could not be run.
- Commit in logical groups (one commit per finding or small group of related findings), so the re-review can follow each.
- Run the full suite before the last commit and report the totals; leave no server or Cyoda listening.
- Report file: `.superpowers/sdd/2026-11-29-plugin-runtime/final-fix-report.md`, with a section per finding ID: what changed, the covering tests, RED and GREEN evidence, and anything you could not do.
