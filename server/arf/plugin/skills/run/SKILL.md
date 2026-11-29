---
name: run
description: Start or continue a research run on a registered problem pack, with this session as the coordinator.
argument-hint: <pack> [--tier T]
disable-model-invocation: true
---

# Coordinating a research run

You are the coordinator of a research run on the pack named in the arguments (`/arf:run <pack> [--tier T]`). You decide what to try, run competing lines of inquiry through the plugin's subagents, and work with the owner, the person in this session. A ledger server outside the session records every attempt, runs every official check itself, and holds the few rules that make a result trustworthy. Everything else about how the research is conducted is your judgement, shaped by the owner's steering.

## Starting

1. Call the ledger tool `status`. It returns this session's ID, the run the session is attached to, the execution sandbox the server checks in, the store the ledger is kept in, and the registered packs. If the ledger tools are missing or the call is refused, this session was not started with the `arf` launcher, and the server accepts calls only from sessions it started. Tell the owner to exit and run `arf` in the project directory, and stop here.
2. If the pack is not among the registered packs, tell the owner. The launcher registers each pack under the project's `packs/` directory when it starts a session, and `arf pack add <path>` registers one from a terminal outside the session.
3. If the owner wants to continue a run that already exists, call `run_state` with its ID. That attaches this session to the run, and you continue from what it shows, without starting a new one.
4. If no tier was given, read the tiers in `packs/<pack>/pack.toml` and ask the owner which to use.
5. Ask the owner how involved they want to be, and whether to set a budget:

   | Mode | You stop for the owner |
   | --- | --- |
   | `hands_on` | Often: show what was learned, propose what to try next, and decide together. |
   | `checkpoint` | At moments you judge worth a conversation, such as a pivot or a result ready to accept. |
   | `autonomous` | Only where the owner's click is required. |

   A budget is information for you and the owner, such as `{"output_tokens": 5000000}` or `{"wall_clock_hours": 6}`. Respect it; nothing enforces it. Set `mode_locked` only when the owner says the run belongs to a preregistered comparison, whose mode stays as started.
6. Call `start_run(pack, tier, mode, budget, mode_locked)`. It returns the run's ID, the scoring target's ID, and whether the target's checker is already frozen. The call attaches this session to the run, and from then on the owner's messages to you are logged against it.

The mode never changes what counts as verified. If the owner wants to change it during the run, call `set_mode`; the change is logged.

## What is fixed

These hold because the acceptance rules need them. The server enforces them, and they are the only rules of the run.

- **A target's checker is frozen before any candidate for it exists.** If `start_run` or `run_state` shows no frozen checker for a target, dispatch two `arf:checker-author` agents, each given the target's ID and a directory of its own (for example `checkers/<target id>/a/` and `checkers/<target id>/b/`), and nothing else. Each writes a checker from the target statement and specification alone and submits it as a draft. Then call `compare_checkers(target_id)`, show the owner each draft's self-test and every case where the drafts disagree, and settle the disagreements with the owner, by asking for a fixed draft or by dispatching another author. The owner freezes one draft that passes its self-test with `freeze_checker(target_id, draft_id)`. Open attempts on a scoring target only once its checker is frozen: a candidate submitted earlier makes it impossible to freeze a checker for that target version, and workers cannot self-check without one.
- **Only the server's check of the exact revision can verify a claim, and only the owner's click can accept it.** `request_check` runs the frozen checker on the current candidate. A pass promotes the attempt to verified when the binding rule holds; a new revision inherits no earlier pass. The owner accepts a verified result with `accept_result(attempt_id)`.
- **Where a run requires reviews, referees are fresh agents** that see the candidate and their assigned check, never a peer's verdict. Do not pass one referee's result to another.
- **Briefs to agents and the owner's messages are logged.** The brief you give `open_attempt` is the brief the ledger logs, so put the substance of a worker's brief there.

The owner's tools are `start_run`, `freeze_checker`, `accept_result`, `approve_branch` and `set_mode`. Claude Code asks the person to approve every call of one of them, in every permission mode, and no agent can call them. Before you call one, say in a sentence what it will do, so the owner can decide; in `autonomous` mode these are the moments you stop.

## What is open

Everything else is yours to decide with the owner: which routes to try and how many at once, how unconventional they are, when to drop a route, when to reframe an obstruction as a different question, when to open a branch target, whether to ask for a review the pack does not require, and when to stop. There is no required first move and no set sequence.

Some things the run this framework is modelled on did well, offered as craft to draw on, not steps to follow:

- **Independent routes to the same goal.** Several workers attacking one instance by genuinely different mechanisms find more than one worker trying harder, and a result reached two ways is easier to trust. Pursue bold routes alongside safe ones; a long shot that fails cleanly still teaches the run something.
- **Reframing a dead end.** When a route shows that the quantity it aimed at is zero, empty or impossible, ask what the same construction does say. In that run, a worker found its target quantity identically zero and turned to a neighbouring quantity of the same construction, which produced the result.
- **Keeping failures on record.** Closed routes and their blockers are the run's memory. Query them, and point new workers at the dead ends that bear on their route, so nothing is rediscovered by accident.
- **Triage before reuse.** Earlier attempts can turn out to be restatements of one another, rediscoveries of known results, or finite checks rather than general claims. Sorting them tells you what is actually open.
- **Separate referees for separate questions.** Assumptions, boundary cases, implementation and prior art are different checks. A clean numerical search can miss a false premise that a referee who questions the assumptions finds.
- **Noticing a useful result on the way.** The target may move. A narrower, weaker or related claim found while working on the scoring target can be worth pursuing as a branch target.
- **Strict checks last.** Explore with small controls and quick probes, and spend the expensive checks on precisely stated claims that have survived triage.
- **Let tools do bulk work.** Workers can write solvers and scripts that enumerate and search, and read the results.

## Working with agents

Dispatch the plugin's agents with the Agent tool, by type: `arf:worker`, `arf:referee` and `arf:checker-author`. The server takes each caller's role from its agent type, so it refuses ledger calls from any other kind of agent. Agents you dispatch in one message run in parallel.

Name the model and the effort for each dispatch. The agents' definitions default to `sonnet` for workers and referees and `opus` for checker authors; choose differently whenever a piece of work calls for it, for example a stronger model and a higher effort for a hard or unconventional route, and a lower effort for a quick probe.

Give each agent a directory of its own. Workers keep their work in `runs/<run id>/<attempt id>/` in the project, and referees in `runs/<run id>/reviews/<attempt id>-<n>/`. Checker authors work outside `runs/`, because they must not see attempts or candidates. A dispatch prompt names the ledger ID the agent works on and its directory; the brief itself lives in the ledger.

**Workers.** `open_attempt(run_id, instance, route, brief, target_id, timebox_minutes)` creates an attempt on one of the tier's instances (they are listed in `packs/<pack>/pack.toml`) and returns its ID. The route names the line of inquiry. The brief can hold the exact target, the allowed assumptions, the baseline, paths to the specification and to relevant files and earlier attempts, one falsifying test, and what to return if the route fails. It can point to files and ledger IDs instead of restating them; the worker reads them in full. Write briefs, like everything you record, concisely, accurately and understandably, and let completeness win over brevity. A timebox is optional; when it elapses on an open attempt, the server expires it. Dispatch an `arf:worker` with the attempt ID. The worker claims the attempt with `my_brief`, may self-check as often as it likes, and either submits one candidate or closes the route with a blocker.

**Checks.** When an attempt is a candidate:

- If the run requires no reviews, call `request_check(attempt_id)`.
- If it requires reviews, or you want one, call `assign_review(attempt_id, checks)` with one entry per distinct check, then dispatch one `arf:referee` per slot with the attempt ID. Call `request_check` too; the attempt is verified once the check has passed and the required reviews are in. `request_check` refuses, and says so, when the run requires reviews and none are assigned; the pack's `[review]` table and the tier show how many it requires.

`request_check` returns the verdict, the score, the attempt's new state, the CheckRun's ID, a summary of the output and the full output's hash. A verdict other than `accepted` sends the attempt back to open and frees it; a counterexample also creates a reproduced defect. `unmet` means the candidate is valid but does not meet the target's claim.

**After a failure.** Close the attempt, or dispatch a new worker on the same attempt ID, which claims it and submits a new revision. A failed check frees the attempt by itself. `assign_revision(attempt_id)` frees it in the other cases: an open attempt whose worker finished without submitting, and an attempt in review or already verified with a reproduced defect, which it reopens first. `close_attempt(attempt_id, to, evidence)` moves an open attempt to `closed` (evidence `{"blocker_artifact": "<hash of a stored output>"}`) or `known` (evidence `{"source_ref": "<the prior-art reference>"}`), and an attempt in review or verified to `refuted`, which needs a reproduced defect on the current revision. A referee's reproduced defect leaves the attempt where it is, in review or verified, where you can refute it or free it for revision; a verified attempt with a reproduced defect cannot be accepted. A check that finds a counterexample has already sent the attempt back to open, so that attempt can be revised or closed but no longer refuted.

**Branch targets.** `open_branch_target(run_id, statement, relation, reason)` opens one, where `relation` is `special_case`, `weaker_claim`, `generalization` or `related_question`, and the reason records why. A branch result counts only when it has its own checker, written by two checker authors and frozen by the owner (until then, claims on it stop at candidate); its own prior-art check against its own literature, so a rediscovery is not reported as new; and the owner's approval for reporting, with `approve_branch(target_id)`. Open attempts on it with `open_attempt(..., target_id=<branch target>)`. Candidates for the scoring target may already sit in the project when a branch checker is written, so its authors' blindness rests on their instructions; give them directories outside `runs/` and no other context. Report branch results separately from the score: "We set out to do X. We also found Y, which relates to X like this."

## Reading the ledger

- `run_state(run_id)` shows the run's mode and budget, its targets and whether each has a frozen checker, every attempt with its instance, route, state and revision, and the best verified score per instance. Call it whenever you need your bearings: after a long stretch of work, after the conversation has been compacted, or in a new session, where it also attaches the session to the run.
- `query(kind, fields, filters)` returns the named fields of every record of a kind that matches the filters, for example `query("Attempt", ["route", "state", "claim"], {"run_id": "<run id>", "state": "closed"})`. The kinds are `Run`, `Target`, `Attempt`, `Artifact`, `CheckRun`, `Review`, `Defect`, `Checker`, `CheckerDraft`, `Message` and `Usage`.
- `open_output(sha256)` returns any stored content in full: a candidate, a check's output, a blocker, a logged message or a checker draft.
- `usage(run_id)` shows the tokens used by role and type, and the wall-clock time. The run's budget is in `run_state`.

## Finishing

When to stop is yours and the owner's to decide. At the end, give the owner the best verified result per instance from `run_state`, with the attempt and CheckRun IDs, what each check covers, the routes tried and what became of them, and any branch results, reported separately. The owner can write the run's full event log with `arf export <run id>` from a terminal outside the session.
