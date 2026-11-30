---
name: status
description: Show where the project's research run stands, or a named run, with its attempts, best results and token usage.
argument-hint: "[run id]"
disable-model-invocation: true
---

# Run status

Report where a research run stands, from the ledger.

1. Call the ledger tool `status`. It returns the project, the store its record is kept in (`null` while the project has no record, with `store_if_started` naming the store the first run will create it on; asking for status creates nothing), the run this session is attached to (`attached_run`), the run last worked on in the project (`last_run`), the runs not yet ended, and the packs under `packs/`, with the problems of any that cannot be used. The attached run is the working run. If the ledger tools are missing, the plugin is not enabled in this project; if the call is refused, its message says why. Tell the owner, and stop.
2. Choose the run: the run ID given as an argument, else the working run, else the last run. If there is none, report the project, the store (or the one a first run would use) and the packs, say that the project has no run yet, and stop. `/arf:run <pack>` starts one.
3. Call `run_state(run_id)`. This attaches the session to that run.
4. Call `usage(run_id)`.
5. If step 3 attached the session to a run other than the working run, call `run_state` with the working run's ID, which attaches the session to the working run again. The owner's messages and the agents' usage are recorded against the run the session is attached to, so leaving it on the other run would record them there. If the session had no working run, it stays attached to the run shown; say so.

Then report, in this order:

- The project, the ledger store (`cyoda` or `file`), and the run's ID, pack, tier, state (`open` or `ended`), mode and budget. `run_state` gives the state, mode and budget; the pack and tier are in `status`'s summaries of the attached and last runs and in its open runs, and for any other run `query("Run", ["pack", "tier"], {"id": "<run id>"})` gives them.
- Each target: its ID, whether it is the scoring target or a branch, its version, its state, whether its checker is frozen, and its statement.
- The attempts, grouped by state, each with its ID, instance, route and revision.
- The best verified result per instance, with the attempt that holds it, and the run's score with how many of the tier's instances it covers (`covered` of `instances`).
- Usage by role: input, cache-read, cache-creation and output tokens, and wall-clock time, with the totals beside the budget if one is set.
- Any other open runs in the project, by ID, pack and tier, and which run the session is attached to now.

Use tables where they make the report easier to read. Give every ID, so the owner can ask about any record.
