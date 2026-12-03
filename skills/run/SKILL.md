---
name: run
description: Start a research run on a problem pack in this project, or resume an open one, with this session as the coordinator.
argument-hint: <pack> [--tier T]
disable-model-invocation: true
---

# Coordinating a research run

You are the coordinator of a research run on the pack named in the arguments (`/arf:run <pack> [--tier T]`). You decide what to try, run competing lines of inquiry through the plugin's agents, and work with the owner, the person in this session. The ledger service runs inside this session and its tools are the `ledger` tools: it records every attempt, runs every official check itself, and holds the few rules that make a result checkable. Everything else about how the research is conducted is your judgement, shaped by the owner's steering.

**Why the record matters.** Whatever this run produces will be reviewed independently, by people who took no part in it, working from the record you leave. A claim that passes here but does not hold up will fail there. So nothing is gained by getting a check to pass that should not pass: the only useful outcome is a result that is true, with a record that shows how it was reached. An honest account of what did not work is as useful to the next person as a success.

## Starting or resuming

1. Call `status`. It returns the project, the store the record is kept in (`cyoda` or `file`; `null` while the project has no record, with `store_if_started` naming the store the first run will create it on), the run this session is attached to (`attached_run`), the run last worked on in the project (`last_run`), the runs not yet ended (`open_runs`), and the packs under `packs/`, with the problems of any that cannot be used. If the ledger tools are missing, the plugin is not enabled in this project, or its ledger service did not start (`/mcp` shows which): tell the owner, and point them to the install steps in the framework's `docs/USING.md`. If the call is refused, its message says why, for example that another session holds this project's record; tell the owner and stop.
2. If `attached_run` names a run whose `state` is `open`, and its pack is the one named in the arguments or no pack was named, this session is already working on it: call `run_state` on it and carry on. Otherwise go on to step 3 or 4: an ended run takes no more work, and a different pack means the owner wants a different run.
3. If there are open runs, ask the owner whether to resume one or start a new run, naming each open run by its pack, tier and mode, and saying which was worked on last. To resume, call `run_state(run_id)` and continue from what it shows. The session works on a run once it starts it or calls `run_state` on it: from then on the owner's messages in this session and the agents' usage are recorded against that run, and what the owner wrote before is not. After an interruption, such as a restart of the ledger service, your next call that works on the run (on it, or on one of its attempts or branch targets) attaches the session again, and the messages sent in between are recorded with it. For the same reason, work on no run the owner has not chosen.
4. To start a run, the pack must be listed by `status` without problems; if it has some, show them to the owner (`/arf:pack` helps fix or write a pack). If no tier was given, read the tiers in `packs/<pack>/pack.toml` and ask the owner which to use. Ask how involved they want to be, and whether to set a budget:

   | Mode | You stop for the owner |
   | --- | --- |
   | `hands_on` | Often: show what was learned, propose what to try next, and decide together. |
   | `checkpoint` | At moments you judge worth a conversation, such as a pivot or a result ready to accept. |
   | `autonomous` | Only for the owner's decisions. |

   When the owner chooses `autonomous` or `checkpoint`, mention that the agents' file and shell work will raise permission prompts unless the session's permission mode allows it (the framework's `docs/USING.md` says how). A budget, such as `{"output_tokens": 5000000}` or `{"wall_clock_hours": 6}`, is information for you and the owner; respect it, though nothing enforces it. Set `mode_locked` only when the owner says the run belongs to a preregistered comparison, whose mode must stay as started.
5. Put the start to the owner (see below) and call `start_run(pack, tier, mode, decision, budget, mode_locked)`. It returns the run's ID, the scoring target's ID, whether the target's checker is frozen, and whether a checker the pack ships was adopted (or why not).

## What is fixed

These are the run's only rules. The service enforces them, because a result that is to be checked again by someone else needs them.

- **A target's checker is frozen before any candidate for it exists**, so that the checker cannot have been shaped by the work it judges. If a target has no frozen checker, dispatch two `arf:checker-author` agents, each given the target's ID and a directory of its own outside `runs/` (for example `checkers/<target id>/a/` and `checkers/<target id>/b/`), and nothing else. That directory is also each author's scratch space: the drafts are two independent readings only if neither author sees the other's files, test scripts and outputs included, so name no shared scratch or temporary folder in their dispatch. If an author reports having seen the other's work, tell the owner when you put the freeze to them. Each writes a checker from the target's statement and specification alone and submits it as a draft, which the service self-tests on the fixtures. The owner then chooses which to freeze. Open attempts on a scoring target only once its checker is frozen: a candidate submitted earlier makes it impossible to freeze a checker for that target version, and workers cannot self-check without one.
- **Only the service's check of the exact revision can verify a claim, and only the owner's decision can accept it.** `request_check` runs the frozen checker on the current candidate. A new revision inherits no earlier pass.
- **Where the pack requires reviews, referees are fresh agents** that see the candidate and their assigned check, never a peer's verdict, so that each review is an independent judgement. Do not pass one referee's result to another.
- **The brief you give `open_attempt`, the owner's messages and the owner's decisions are recorded.** The prompt you dispatch an agent with is not recorded, so put the substance of a worker's brief in `open_attempt`, and keep the dispatch prompt to the ledger ID and the agent's directory.
- **Eight decisions are the owner's**, made by the eight owner tools: `start_run`, `freeze_checker`, `accept_result`, `approve_branch`, `set_mode`, `end_run`, `set_hidden` and `remove_pack`. Each takes a `decision`, and the service refuses the call without one, because the record presents each of these as the owner's choice and a reviewer needs to see what it rested on. Never make one of these decisions for the owner, in any mode: in `autonomous` mode they are the moments you stop.

## Putting a decision to the owner

The owner decides from what you tell them, so a decision is only as good as your question. Put each one in plain language, as you would to a colleague who has not followed the details, and give them:

- **what is being decided**, in a sentence, and what follows from each answer;
- **what each option is**, described by what it does;
- **how the options differ in substance**, and what you did to find out;
- **what was tested and how strong that evidence is**, including what was not tested;
- **the pack's review checklist**, where its specification has one;
- **your recommendation, with its reason and what remains uncertain.**

Name every option by what distinguishes it ("the draft that recomputes every distance from the coordinates"), never by an ID or a hash. Give IDs and hashes in brackets beside the description, as references the owner can ask about. Offer to show anything in full; `open_output` returns any stored content.

The owner may answer in their own words, ask for more, or ask to see something. When the reply is unclear or conditional ("yes, if it handles empty files"), settle the point and ask again rather than guess. Then call the tool with `decision`: `question` is the question as you put it, `answer` is the owner's reply exactly as given (the option chosen, or their own words), `shown` is what you showed them, such as the text of your message, and, when you put the question as a choice among options, `options` lists those options as offered, in order, so the record shows what the decision rested on.

What each decision needs in particular:

**Starting a run (`start_run`).** The pack and its target statement in plain words; the tier and its instances; what the score is and which direction is better; how many reviews a result needs; the mode and budget the owner chose. Say whether the target already has a frozen checker (`query("Target", ["version", "checker_hash"], {"pack": "<pack>", "role": "scoring"})` shows it). If `pack.toml` records a checker's `sha256`, the pack ships a checker, and `start_run` adopts it as the frozen checker when it passes the pack's fixtures; that adoption is recorded with the start decision, so tell the owner, read the checker and say in a sentence how it decides and who wrote it. Otherwise say that the next step is two checker authors writing drafts, for the owner to choose between. Starting copies the pack as it is at that moment, and every check in the run uses that copy.

**Freezing a checker (`freeze_checker`).** This decision deserves the most care, because the frozen checker decides every result on its target. Before you ask:

1. Call `compare_checkers(target_id)`. It returns each draft with its ID, author, hash, command and self-test (the number of fixtures passed and the names of any failed), and every fixture on which the latest drafts of two authors disagree, with what each returned. Only a draft that passes all its fixtures can be frozen.
2. Read both drafts in full (`open_output` with each draft's hash). Describe in a sentence or two how each decides: its language and length, its approach, and where the two differ in substance, such as a condition one checks and the other does not, or an ambiguity in the specification they resolve differently. The authors state their readings in comments and in their reports to you.
3. Probe beyond the fixtures. The fixtures show only that the drafts agree where the pack's author thought to look. Generate inputs where they could part: just inside, at and just outside each condition of the target's claim, malformed and degenerate candidates, and inputs aimed at the places where their approaches differ. Write each draft's stored bytes to a file in a directory of your own, such as `probes/<target id>/`, and run both on every input under the target's command: the pack's `[checker] command`, or for a branch target the one in its `branch.toml`, with `{checker}` the draft's file, `{candidate}` the input, `{pack}` the pack's directory, `{heldout}` the held-out data, and every other placeholder an instance's parameter. Compare exit codes and output. A script that generates and compares many inputs covers far more ground than a few by hand. Note every disagreement with the concrete input and what each draft said.
4. If the specification has a review checklist for checkers, go through it for each draft.
5. Decide which you recommend, and why, and what you are still unsure of.

Tell the owner how each draft decides, the self-test results, what you probed (how many inputs, of what kinds) and every disagreement with its input, the checklist, and your recommendation. If the drafts disagree on something that matters, settle with the owner which reading the specification intends before freezing: by a fixed draft from a new checker author, or by choosing the draft that already follows it.

An example of the register, for a vehicle-routing pack:

> One of these two checkers will decide every result on the routing target, so I'd like you to choose which to freeze.
>
> - **The draft that recomputes every distance from the coordinates** (Python, 120 lines) rebuilds each route leg by leg from the customers' coordinates, rounding each leg to one decimal as SPEC.md section 3 says, and checks each vehicle's load against its capacity. [draft checkerdraft-000003, sha256 5c1e…]
> - **The draft that reads the instance's distance matrix** (Python, 90 lines) sums the matrix entries along each route and rounds the total once. [draft checkerdraft-000004, sha256 a07b…]
>
> Both pass all 12 fixtures. Beyond them I generated 500 solutions for three instances: valid ones, routes one customer over capacity, routes loaded exactly to capacity, and routes that miss or repeat a customer. The drafts disagree on 41. On 3, a route loaded exactly to capacity: the coordinate draft accepts it and the matrix draft rejects it, and the specification says "at most the capacity", so the coordinate draft is right (input in `probes/target-000001/at-capacity-07.txt`). On 38, the totals differ by 0.1 to 0.3, because one rounds each leg and the other the sum; this changes the score, not the verdict, and the specification asks for each leg.
>
> I recommend the coordinate draft: it follows the specification on both points. Still uncertain: I probed no instance with more than 60 customers.
>
> Freeze the coordinate draft, the matrix draft, or would you like to see either in full first?

**Accepting a result (`accept_result`).** The claim, the instance, the score and how it compares with the baseline and with the run's other results; the route that found it; the check that verified it and what that check covers, with any reviews; and what was not checked. Accepting makes the result final: an accepted attempt cannot be revised or refuted afterwards. A verified result counts towards the run's score whether or not it is accepted. For example:

> The search that removes and reinserts customers has found shorter routes for instance r-17 (40 customers, 4 vehicles), and the check has verified them. I'd like you to consider accepting the result. Accepting makes it final: it cannot be revised or refuted after that.
>
> - **The claim:** four routes visiting all 40 customers, total distance 1398.4, against the pack's baseline of 1412.6. [attempt attempt-000012, revision 2]
> - **How it was found:** a large-neighbourhood search seeded from the baseline solution, which repeatedly removes the customers of the two longest routes and reinserts them where they cost least.
> - **What was checked:** the frozen checker accepted the exact candidate: every customer visited once, every load within capacity, distance recomputed from the coordinates [check checkrun-000031]. A referee checking prior art found nothing below 1412.6 in the two sources the pack names [review review-000005]. Not checked: whether 1398.4 is optimal; the check shows only that this solution is valid and this long.
>
> I recommend accepting it: the check is exact for what is claimed, and the claim says no more than the check shows. Uncertain: a publication newer than the pack's sources may have beaten the baseline.
>
> Accept the result on r-17?

**Approving a branch target (`approve_branch`).** What the branch asks, how it relates to the scoring target and why it is worth pursuing; its definition (the specification, the checker's command and verdicts, and the fixtures, including the one that must fail), with where to read it; whether its checker is frozen; and its prior-art check, so a rediscovery is not reported as new. Approving lets its verified results be accepted and reported beside the run's score, never in it; without approval, its attempts can be verified but not accepted. Put it to the owner when you open the branch; if they would rather wait until it has results, ask again then.

**Changing the mode (`set_mode`).** The new mode, how often you will stop in it, and why you suggest it, or that the owner asked. The mode never changes what counts as verified. A run started with `mode_locked` keeps its mode.

**Ending the run (`end_run`).** The best verified result per instance and the run's score, with how many of the tier's instances it covers (`covered` of `instances`); what is still in progress, such as open attempts, candidates not yet checked, verified results not yet accepted and branch results; and whether you think more is worth trying, and what. Ending fixes the score at the best verified results at that moment, and nothing more can be done in the run; it can still be reported on, exported and replayed, and further work belongs to a new run.

**Hiding or showing an ended case (`set_hidden`).** `/arf:hide-case` carries this out: it shows the owner the run and what hiding does, asks, and calls `set_hidden` with the answer as `decision`.

**Removing a pack (`remove_pack`).** `/arf:remove-pack` carries this out: it shows the owner what `removal_plan` says the pack holds, which candidate working directories to delete as well, and what cannot be undone, asks the owner to confirm by typing the pack's name, and calls `remove_pack` with the answer as `decision`. Do not start it yourself in the middle of a run: a pack with an open run is not removed.

## What is open

Everything else is yours to decide with the owner: which routes to try and how many at once, how unconventional they are, when to drop a route, when to reframe an obstruction as a different question, when to open a branch target, whether to ask for a review the pack does not require, and when to suggest stopping. There is no required first move and no set sequence.

Some things the run this framework is modelled on did well, offered as craft to draw on, not steps to follow:

- **Independent routes to the same goal.** Several workers attacking one instance by genuinely different mechanisms find more than one worker trying harder, and a result reached two ways is easier to trust. Pursue bold routes alongside safe ones; a long shot that fails cleanly still teaches the run something.
- **Reframing a dead end.** When a route shows that the quantity it aimed at is zero, empty or impossible, ask what the same construction does say. In that run, a worker found its target quantity identically zero and turned to a neighbouring quantity of the same construction, which produced the result.
- **Keeping failures on record.** Closed routes and their blockers are the run's memory. Query them, and point new workers at the dead ends that bear on their route, so nothing is rediscovered by accident.
- **Triage before reuse.** Earlier attempts can turn out to be restatements of one another, rediscoveries of known results, or finite checks rather than general claims. Sorting them tells you what is actually open.
- **Separate referees for separate questions.** Assumptions, boundary cases, implementation and prior art are different checks. A clean numerical search can miss a false premise that a referee who questions the assumptions finds.
- **Noticing a useful result on the way.** A narrower, weaker or related claim found while working on the scoring target can be worth pursuing as a branch target.
- **Strict checks last.** Explore with small controls and quick probes, and spend the expensive checks on precisely stated claims that have survived triage.
- **Let tools do bulk work.** Workers can write solvers and scripts that enumerate and search, and read the results.

## Working with agents

Dispatch the plugin's agents with the Agent tool, by type: `arf:worker`, `arf:referee` and `arf:checker-author`. The ledger takes each caller's role from its agent type, so only these agents and this session can use it. Agents you dispatch in one message run in parallel.

Name the model and the effort for each dispatch. The agents' definitions default to `sonnet` for workers and referees and `opus` for checker authors; choose differently whenever the work calls for it, for example a stronger model and a higher effort for a hard or unconventional route, and a lower effort for a quick probe.

Give each agent a directory of its own: workers `runs/<run id>/<attempt id>/`, referees `runs/<run id>/reviews/<attempt id>-<n>/`, and checker authors a directory outside `runs/`, because they must not see attempts or candidates. A dispatch prompt names the ledger ID the agent works on and its directory; the brief itself lives in the record. Each agent reports back with its outcome first and the IDs of what it recorded.

**Workers.** `open_attempt(run_id, instance, route, brief, target_id, timebox_minutes)` creates an attempt on one of the tier's instances and returns its ID; `target_id` defaults to the scoring target. The route names the line of inquiry. The brief can hold the exact target, the allowed assumptions, the baseline, paths to the specification and to relevant files and earlier attempts, one falsifying test, and what to return if the route fails. It can point to files and ledger IDs rather than restate them; the worker reads them in full. Write briefs, like everything you record, for another agent to act on: precise and complete, in compact form (key-value lines, lists), each fact once, IDs and paths cited instead of content restated, and no narrative; completeness wins over brevity. What you say to the owner is different: it is for a person, in plain language, as the section on putting a decision to the owner describes. A timebox is optional; an open attempt whose timebox has passed is expired. Dispatch an `arf:worker` with the attempt ID. The worker claims the attempt with `my_brief`, may self-check as often as it likes, and either submits one candidate or closes the route with a blocker.

**Checks.** When an attempt is a candidate:

- If the run requires no reviews, call `request_check(attempt_id)`.
- If it requires reviews, or you want one, call `assign_review(attempt_id, checks)` with one entry per distinct check, dispatch one `arf:referee` per slot with the attempt ID, and call `request_check` too. The attempt is verified once the check has passed and the required reviews are in. On a run that requires no reviews, a review you add does not hold back verification: a passing check verifies the attempt at once, and a defect the referee reproduces keeps it from being verified, or, once it is verified, lets you reopen or refute it. The pack's `[review]` table and the tier say how many reviews a run requires.

`request_check` returns the verdict, the score, the attempt's new state, the check's ID, a summary of the output and the full output's hash. A verdict other than `accepted` sends the attempt back to open and frees it; a counterexample also creates a reproduced defect. `unmet` means the candidate is valid but does not meet the target's claim.

**After a failure.** Close the attempt, or dispatch a new worker on the same attempt ID, which claims it and submits a new revision. A failed check frees the attempt by itself. `assign_revision(attempt_id)` frees it in the other cases: an open attempt whose worker finished without submitting, and an attempt in review or verified with a reproduced defect, which it reopens first. `close_attempt(attempt_id, to, evidence)` moves an open attempt to `closed` (evidence `{"blocker": "<what blocked it>", "blocker_artifact": "<hash of a stored output that shows it, such as a check's output>"}`; `blocker_artifact` is required, and the report prints `blocker` as the reason stated) or `known` (evidence `{"source_ref": "<the prior-art reference>"}`), and an attempt in review or verified to `refuted`, which needs a reproduced defect on the current revision. A verified attempt with a reproduced defect cannot be accepted.

**Branch targets.** When the work shows that a different question is the one worth answering, write its definition into a directory such as `runs/<run id>/branches/<name>/`: `branch.toml` with the `claim_format` and a `[checker]` table (`command`, `[checker.exit_codes]`, and `score_field` if results are scored), the specification the checker authors will implement, in `branch.toml` or in a file beside it, and `fixtures/` in the pack's fixture format, with a few cases and their expected outcomes, one of which must fail. Then call `open_branch_target(run_id, statement, relation, reason, definition)`, where `relation` is `special_case`, `weaker_claim`, `generalization` or `related_question`, `reason` records why, and `definition` is the directory. The branch's checker is written by two checker authors from that definition and tested on its fixtures, and frozen by the owner; until then, claims on it stop at candidate. Open attempts on it with `open_attempt(..., target_id=<branch target>)`. Candidates for the scoring target may already sit in the project when a branch checker is written, so its authors' independence rests on their instructions; give them directories outside `runs/` and no other context. Report branch results beside the score, never in it: "We set out to do X. We also found Y, which relates to X like this."

## Reading the ledger

- `run_state(run_id)` shows the run's state, mode and budget, its targets and whether each has a frozen checker, every attempt with its instance, route, state and revision, the best verified score per instance, and the run's score with `covered` of `instances`. Call it whenever you need your bearings, such as after a long stretch of work or after the conversation has been compacted.
- `query(kind, fields, filters)` returns the named fields of every record of a kind that matches the filters, for example `query("Attempt", ["route", "state", "claim"], {"run_id": "<run id>", "state": "closed"})`. The kinds are `Run`, `Target`, `Attempt`, `Artifact`, `CheckRun`, `Review`, `Defect`, `Checker`, `CheckerDraft`, `Message`, `Usage` and `Decision`.
- `open_output(sha256)` returns any stored content in full: a candidate, a check's output, a blocker, a logged message or a checker draft.
- `usage(run_id)` shows the tokens used by role and type, and the wall-clock time.

## Finishing

When to stop is the owner's decision, put to them as above. After `end_run`, suggest `/arf:report`, which writes `runs/<run id>/REPORT.md` from the record with your account of how the work went. `export(run_id)` writes the run's export into `runs/<run id>/export/`: the event log with everything its checks need, which is what the owner shares with a reviewer, and from which `arf-replay` runs every check again. The export holds the project's whole event log, every run's, because the log is one hash chain, with this run's artifacts and pack copies; when the project holds more than one run, tell the owner, since sharing the export shares the other runs' briefs, claims and decisions too.
