---
name: status
description: Show the state of the current research run, or of a named run, and its token usage.
argument-hint: "[run id]"
disable-model-invocation: true
---

# Run status

Report where the research run stands, from the ledger.

1. Call the ledger tool `status`. It returns this session's ID, the run the session is attached to, the execution sandbox the server checks in, the store the ledger is kept in, and the registered packs. Note the run the session is attached to: it is the working run. If the ledger tools are missing or the call is refused, this session was not started with the `arf` launcher: tell the owner to exit and run `arf` in the project directory, and stop here.
2. Choose the run: the run ID given as an argument, or else the run the session is attached to. If there is neither, report the session, the ledger store, the execution sandbox and the registered packs, say that no run is attached, and stop. `/arf:run <pack>` starts one.
3. Call `run_state(run_id)`. If the run is not the working run, this attaches the session to it for now.
4. Call `usage(run_id)`.
5. If step 3 attached the session to a run other than the working run, call `run_state` with the working run's ID, which attaches the session to the working run again. The owner's messages and the agents' usage are recorded against the run the session is attached to, so a session left on the other run would record the working run's messages and usage there. Say which run the session is attached to at the end. If the session had no working run, it stays attached to the run shown, and say so.

Then report, in this order:

- The session ID, the ledger store (`cyoda` or `file`), the execution sandbox (`seatbelt`, `bubblewrap`, or `none`, which means checks run without one), and the run's ID, mode and budget.
- Each target: its ID, whether it is the scoring target or a branch, its version, its state, whether its checker is frozen, and its statement.
- The attempts, grouped by state, each with its ID, instance, route and revision.
- The best verified score per instance, with the attempt that holds it.
- Usage by role: input, cache-read, cache-creation and output tokens, and wall-clock time, with the totals beside the budget if one is set.

Use tables where they make the report easier to read. Give every ID, so the owner can ask about any record.
