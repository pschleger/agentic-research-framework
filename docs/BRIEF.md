# Agentic research with independent verification

This brief describes a framework for agentic research. A coordinator runs competing lines of inquiry through worker agents, keeps a ledger of what was tried, and accepts a claim only after an independent check. Each problem plugs in as a self-contained problem pack. The framework ships as a Claude Code plugin and runs inside one session on a Claude subscription.

The brief covers the case it is modelled on, the framework, the ledger, the evaluation, and how to measure whether coordination helps. How the plugin implements all this is in [`docs/superpowers/specs/2026-11-28-plugin-core-design.md`](superpowers/specs/2026-11-28-plugin-core-design.md). The detailed specifications for the two packs live with them:

- [`packs/event-totals/SPEC.md`](../packs/event-totals/SPEC.md)
- [`packs/covering-designs/SPEC.md`](../packs/covering-designs/SPEC.md)

## 1. The case: Anthropic's August 2026 zeta experiment

Anthropic reports an unreleased Claude research model, two Claude Code sessions, and 31 million output tokens in total. The productive session involved about 60 subagent launches. The revised paper reports an asymptotic lower bound of about 67.25% for zeros of the Riemann zeta function that are both simple and on the critical line. The previous best for the same quantity, by Pratt, Robles, Zaharescu and Zeindler, was about 40.7%. Without the simplicity condition, their bound was about 41.7%, which Anthropic's summary rounds to 41.6%. [1][s1] [4][s4] [8][s8] [9][s9]

| Stage | What happened in the August run |
| --- | --- |
| Triage earlier work | The coordinator reviewed a ledger of 106 surviving ideas from an earlier effort. It identified rediscoveries, equivalent restatements and finite checks, then passed the ledger to new workers as a record of approaches already tried. [2][s2] |
| Reframe an obstruction | Worker E2 found that the proposed negative-index quantity was identically zero in the relevant finite setting. It examined the positive index of the same construction and returned a candidate lower bound instead. [2][s2] [3][s3] |
| Audit the candidate | Separate referees examined localization, analytic inputs and counting. Two spotted a false premise about a matrix even after numerical counterexample searches had come back clean. A later referee made the repair rigorous. [2][s2] |
| Strengthen and formalize | E2-pairs extracted a reusable rank-trace inequality. A second agent re-derived it from its statement. Anthropic reports expert review and a Lean formalization that passed Comparator. [1][s1] [2][s2] [3][s3] [6][s6] |

Three features of the run shape the framework:

- **The target moved.** The run set out to attack the Riemann hypothesis and produced a bound on a related question.
- **The human stayed in the loop.** The human's input was mostly encouragement to keep going, and the post credits it with helping. The framework widens this into steering and collaboration.
- **Formal checking came last.** The public summary places the Lean formalization after the result was found, alongside human review, not during exploration. [1][s1]

The August sources document task-specific agent briefs. They give no implementation details for reusable Claude Skills or a private orchestration configuration, so everything below is a proposed adaptation. [1][s1] [2][s2] [3][s3]

## 2. The framework

### Roles

| Role | Responsibility |
| --- | --- |
| Human owner | Freezes the scoring target, baseline, budget and success criteria at the start of each run. Steers and collaborates with the coordinator. Freezes checkers, approves branch results for reporting, and owns the decision to accept or publish. These steps need the person's own confirmation and cannot be performed by a model; for a pack that permits it, the owner may give the confirmation to accept and publish once for a run, at its start. |
| Coordinator | The owner's Claude Code session. Chooses what to try next and gives workers independent routes to the same goal. Opens a branch target when a useful pivot appears, and records why. |
| Research workers | Subagents, each in its own working directory. Return an exact claim, a tested artifact or a reproducible reason to close the route. Record their work in the ledger before reporting. |
| Referees | Run distinct checks on assumptions, boundary cases, implementation and prior art. Do not see peers' verdicts. A re-derivation worker gets only the claim and the allowed inputs. |
| Checker authors | Write a target's checker from its statement and specification alone, in a fresh context with no access to attempts or artifacts. |
| Verifier | A function of the ledger service, not an agent. Runs the frozen checker on the exact candidate revision in a clean directory, and records the result, its scope and a replay command. |

Every brief to an agent and every message from the owner is logged. In August, human input apparently mattered, so it is part of the method and belongs on the record.

### Collaboration

At the start of a run the owner chooses how involved to be:

- **Hands-on.** The coordinator stops often, shows what it learned, and decides the next moves with the owner.
- **Checkpoint.** The coordinator works on its own and stops at moments it judges worth a conversation, such as a pivot or a result ready to accept.
- **Autonomous.** The coordinator stops only where the owner's confirmation is required.

The mode never changes what counts as verified. A mode switch is logged.

### What is fixed and what is open

The acceptance rules below are the guardrails. Everything else about how the research is conducted is the coordinator's judgement under the owner's steering: which routes to try, how many at once, how unconventional they are, when to drop one, when to pivot and when to stop. The framework is meant to free the coordinator to pursue bold ideas along competing routes, not to walk it through a fixed sequence. The August run's moves, such as independent routes, reframing an obstruction and keeping failures on record, are craft to draw on.

Agents write concisely and precisely by instruction, never under length limits, and nothing relevant is cut to save tokens. Findings are recorded once in the ledger and cited by ID afterwards.

### Handoffs

**Worker brief.** The exact target version, allowed assumptions, baseline and paths to relevant artifacts. One falsifying test, and what to return if the route fails. A timebox. The worker may propose a different mechanism or a useful narrower claim.

**Attempt record.** The claim, assumptions, source references, commands, artifacts, strongest test and unresolved dependencies, under a stable ID. Each revision is numbered and linked to its parent. A minimal failing case is kept whenever one exists.

### Acceptance rules

These rules apply to every pack, every target and every run. The rest of this brief and the pack specs refer back to them.

1. **Replayable before review.** A claim enters review only with an artifact and a replay command.
2. **Counterexamples decide.** A reproduced counterexample sends the claim back for revision or closes it.
3. **Independent derivation.** Only a checker derived independently from the frozen specification can accept a claim. It is written and frozen before any candidate exists for its target. Its authors are agents working from the specification alone in a fresh context, who have not produced or seen any claim. Two authors write it independently, and the two versions are run against the pack's fixtures, its negative controls and generated inputs. The owner reviews any disagreement and freezes one version. Separate contexts give process isolation, not independence of judgement, and the cross-check between two authors is the guard against a blind spot shared with the candidates.
4. **Self-checks are evidence, not acceptance.** Agents may read and run the pinned checker, and should check their own work. Acceptance happens only when the ledger service runs the pinned checker on the exact candidate revision. Only held-out test data is withheld from agents.
5. **Bound to a revision.** A pass counts only for the exact revision and artifact it checked (Section 4).
6. **Scope recorded.** Every accepted result records what its check covers: an exhaustive check covers a declared finite space, a test covers its inputs, and only a proof covers the general claim.
7. **Strict checks go last.** Exploration stays cheap, with small controls and numerical probes. The expensive checks run on precisely stated claims that survived triage.

A pack may permit a **standing acceptance**: the owner's start decision then includes accepting, and publishing, each result the service's check verifies on the scoring target, and the service records which decision each acceptance rests on. It does not change what counts as verified, and it covers accepting and publishing only; freezing a checker, approving a branch target, changing the mode and ending the run stay the owner's.

## 3. Problem packs and target drift

### A problem-agnostic core

The **core** holds the ledger and its workflow, the roles, the acceptance rules, budget accounting and logging. It contains no problem-specific logic. Everything specific to a problem lives in a **problem pack**, described by a `pack.toml` manifest.

| Pack component | What it provides |
| --- | --- |
| Target statement | The question, a claim format and a version number |
| Instances | The problem instances in each tier, each with an ID, parameters and optional starting artifacts. The core passes the parameters to the checker without interpreting them. |
| Checker | Takes a claim, its artifact, the target version and the baseline revision. Returns a verdict, its scope and a replay command. Deterministic and pinned by hash. Frozen once per target version, so every run uses the same one. |
| Verdict mapping | Maps the checker's verdicts onto the core set: accepted, unmet (valid, but the claim is not met), rejected with counterexample, malformed, alarm, error |
| Checker self-test | Fixtures with expected verdicts, run by the core before it trusts the checker |
| Baseline | What is already known, with sources and a revision ID |
| Score | How accepted results become a number, fixed for each run |
| Allowed inputs | Data, tools, solvers and network policy |
| Held-out data | Optional test data withheld from agents |
| Access policy | What agents may read and run. The default is read and run, never write. |
| Source of units | Optional. For a tier whose instances are handed out one at a time by an outside source, the commands that take a unit, keep its lease alive and hand it back, and the forms a unit's ID and parameters must take. A unit taken is an instance of the run. |
| Standing acceptance | Optional. Permits the owner to give, at the start of a run, the confirmation to accept and publish each verified result. |
| Publish step | Optional. The command that publishes an accepted result and reports a reference, such as a pull request's address. |
| Workspace and precondition | Optional. A directory in the project outside the pack that its commands use, with its revision recorded; and a command that must pass before a run starts. |
| Environment and time limits | Optional. The environment variables the pack's commands receive besides `PATH` and `TMPDIR`, and the time limits of its checks and commands. |

**Agnosticism test.** Two packs of different shape must run on the same unchanged core. If either needs a change to the core, problem logic has leaked into it.

### Target drift

Each run has one **scoring target**, frozen at the start. The run is scored against it and nothing else.

During the run, the coordinator or a worker may open a **branch target**: a narrower claim, a weaker one, a generalization or a related question. Exploring a branch needs no approval and is charged to the same budget. Starting a new run for every pivot would remove one of the behaviours the framework is meant to study: whether the coordinator recognizes a useful result while work is underway and pursues it.

A branch result counts only when:

- **Lineage is recorded:** its parent target and how the two relate, whether special case, weaker claim, generalization or related question;
- **It has its own baseline:** a prior-art check against its own literature, so a rediscovery is not reported as new;
- **It has its own checker,** meeting acceptance rule 3. A branch checker is often written after the pivot, so its authors see only the branch's target statement, never the candidate. Until it is frozen, claims on the branch stop at "candidate";
- **The human owner approves it for reporting.**

Branch results are always reported separately from the score: "We set out to do X. We also found Y, which relates to X like this."

## 4. The ledger

Long runs produce more attempts and artifacts than a coordinator's context can hold. The first August session alone tried 650 ideas. The ledger lives in a store, and agents get queries rather than dumps. [1][s1]

**Store.** The ledger is held in a local cyoda-go instance, an entity database with workflow state machines and a full audit history, or in a plain event log where cyoda-go is not installed. Agents work through a ledger service, which runs inside the session, takes each caller's role from the plugin's hook, evaluates the guards, and runs the verifier. See [`docs/ledger-cyoda.md`](ledger-cyoda.md). [7][s7]

**Interface.** The ledger service offers: create, revise, get by ID and revision, query by field, transition with evidence, freeze a checker, history, and export. Each role sees only the operations it needs. Export writes every entity and transition to an append-only, hash-chained JSON Lines file, alongside a content-addressed artifact store, so a run can be replayed and audited without the backing store. A file-based ledger in [`server/arf/ledger/`](../server/arf/ledger/) replays an export under the same guards; it is the independent auditor and the test double.

| Entity | Key fields |
| --- | --- |
| Run | scoring_target_id, scoring_target_version, baseline_rev, fixture_rev, required_reviews, pack, mode, budget. Frozen at the start of the run. |
| Target | id, version, parent_version, relation, role (scoring or branch), statement, baseline_rev, checker_hash, checker_author, approved_by. States: proposed, specified, checker frozen, active, retired. Only the human owner freezes a checker, once per target version, and only while no candidate exists for it. |
| Attempt | id, revision, parent_id, target_id, target_version, instance, route, claim, assumptions, strongest_test, blocker. Each revision is immutable. |
| Artifact | id, attempt_id, attempt_revision, kind, sha256, uri, size. Bytes live in content-addressed storage. |
| CheckRun | id, attempt_id, attempt_revision, candidate_sha256, target_version, checker_hash, baseline_rev, fixture_rev, command, exit_code, verdict, scope, score, environment_digest. Created only by the ledger service. Never updated after creation. |
| Review | id, attempt_id, attempt_revision, candidate_sha256, referee_id, assigned_check, result, evidence_artifact |
| Defect | id, attempt_id, attempt_revision, root_cause, stage_caught, minimal_trace, failing_candidate. Filed by a referee or the ledger service, never by the attempt's author. Marked reproduced only by the ledger service. Deduplicated by root cause. |
| Message | id, sender, recipient, content hash. Every brief to an agent and every message from the owner. |
| Usage | agent, role, attempt, tokens by type, wall-clock time, transcript, message_ids |
| Unit | id, run_id, unit, params, text, lease, revision, state (held, published, handed_back, withdrawn, lapsed), reason. A unit of work a run took from its pack's source; created only by the ledger service. |

| Transition | Guard |
| --- | --- |
| open → candidate | A candidate Artifact for the current revision, with a replay command |
| candidate → in_review | Referees assigned, or a check requested when the pack requires no reviews |
| in_review → open | A check of the current revision that did not pass, or a reproduced Defect |
| in_review → refuted | A reproduced Defect, and the coordinator closes the route |
| in_review → verified | The binding rule below |
| open → known | A source reference showing prior art |
| open → closed | A reproducible blocker |
| open → expired | Timebox elapsed |
| verified → refuted | A reproduced Defect filed after verification, and the coordinator closes the route |
| verified → open | A reproduced Defect filed after verification, and the attempt is freed for revision |
| verified → accepted | Only by the human owner, or by the service under the standing acceptance the owner gave when the run started; and only while no reproduced Defect stands against the current revision |

**Binding rule.** At the moment of promotion to verified, a passing CheckRun and the required Reviews must all match the attempt as it stands:

- attempt_revision equals the current revision;
- candidate_sha256 equals the digest of the current candidate artifact;
- checker_hash equals the checker frozen for the attempt's target version, and the checker's author did not produce any revision of the attempt;
- baseline_rev and fixture_rev equal the run's frozen values;
- the CheckRun's verdict is accepted, and the ledger service created it.

A new revision inherits no earlier passes. Without this rule, revision 1 could pass and revision 2 could be promoted on revision 1's result.

**Retention.** Keep every entity. For every claim the run says can be replayed, keep the candidate artifact and the checker build that judged it, including the failing implementation behind each reproduced defect. A minimal trace alone cannot reproduce a defect in a deleted implementation. Delete only artifacts that no CheckRun, Review or Defect refers to. A worker receives its own attempt and the artifacts named in its brief, nothing else. A checker author receives the target statement and specification, nothing else.

**Semantic search.** Not needed at the start. Add it when a measured trigger fires: repeated work that exact lookup failed to surface. Log a "missed duplicate" whenever triage or a referee finds an attempt repeating closed or known work that a field query did not return, and set the threshold in the preregistration. Treat semantic matches as suggestions for the coordinator, never as an automatic move to known.

## 5. Evaluation

The framework is evaluated in three stages.

1. **Conformance.** A suite checks the framework's own rules against ordinary failure on a small example tier: promotion on an earlier revision's pass, an owner action with no recorded decision, a check with a checker that no longer matches its frozen hash, and an export altered after the fact. The first three must be refused, and the altered export must fail replay.
2. **Pilot B: smaller covering designs.** A real search problem with cheap verification. It tests whether coordination improves the search. Beating open records is a stretch goal: nothing yet gives a basis for estimating what a record improvement would cost.
3. **A second pack of a different shape,** run on the unchanged core as the agnosticism test. Pilot A, daily totals from an event stream, is a candidate: a real engineering problem with a known solution strategy, where the candidate is a program and defects come with minimal traces.

| | Pilot A: daily totals from an event stream | Pilot B: smaller covering designs |
| --- | --- | --- |
| Field | Software engineering: data pipelines | Mathematics: combinatorics |
| What the agents solve | An implementation that processes events incrementally, recovers from crashes and respects resource limits | A set of blocks smaller than the starting design that still covers every required subset |
| Checker | A reference oracle computes the expected outcome from the whole log. A test runner compares the candidate's durable state with it on every tested trace and crash schedule. | A program verifies coverage and counts blocks |
| What a pass establishes | Agreement with the oracle on the tested traces and crash schedules, not general correctness | An upper bound on the covering number. Optimality or a new public record needs more evidence. |
| Score | Pass or fail, then elapsed time and peak memory | Best verified block count per cell at the end of the budget |
| Held-out data | Final replay traces and their crash schedules | Reserve designs in the calibration tier |
| Answer already known? | Yes | Not in the stretch tier |
| Purpose | Exercise review, defects and program candidates on the same core | Test whether coordination helps |

### Pilot A in one page

A stream of payments and refunds feeds a report of daily totals. The incremental version keeps running totals instead of recomputing from the whole history. The hard part is failure. Messaging systems deliver at least once, so after a crash or retry the same event can arrive again. A careless processor then counts it twice. [10][s10]

The spec separates **replay**, where the same log position is redelivered after a restart, from **duplication**, where a second copy of an event appears at a different position. It defines five crash points and three recovery invariants: terminal agreement, prefix agreement and halt stability. The flat-memory requirement applies to the dedup state only.

The pilot is a poor test of coordination, because standard techniques solve it. It is a good test of the framework. Six seeded broken candidates must each be caught with a minimal failing trace. Two oracles written independently from the same spec are compared. Every finding must replay from the ledger export. See [`packs/event-totals/SPEC.md`](../packs/event-totals/SPEC.md).

### Pilot B in one page

A (v, k, t) covering design is a collection of k-element blocks drawn from v items such that every t-element subset lies inside at least one block. C(v, k, t) is the smallest number of blocks that can do this. For most cells only bounds are known, and improving the best-known design is an active research area. [11][s11]

Search is hard and checking is easy. For C(12, 6, 4), now known to be 41, there are about 4.75 × 10^71 ways to choose 41 distinct blocks, yet checking one proposal takes 615 marking operations and a scan. [12][s12]

The pilot runs in three tiers:

1. **Calibration.** Three cells, each with a locally irreducible starting design and a smaller verified design held in reserve. Three setups: a standalone solver that uses no model; a single agent with access to the solver; and a coordinator with workers, using the same solver tools. Solvers enumerate candidates; agents read the results and spend tokens on choosing approaches, interpreting failures and deciding what to try next. The token budget per cell for each agent arm is set in the preregistration, with the same CPU and wall-clock limits for all three setups. An evolutionary framework that calls a model on each step is not a no-model baseline; if one is used, it is a declared fourth setup under the same token budget.
2. **Benchmark comparison.** 24 cells; both agent arms start from the same designs. Agents do not receive the record table or record designs.
3. **Stretch.** Live records from a frozen snapshot as starting designs. A design the checker accepts below the snapshot record is an improvement over the frozen baseline. Claiming a new public record needs a separate novelty check.

See [`packs/covering-designs/SPEC.md`](../packs/covering-designs/SPEC.md).

## 6. Measuring the workflow

All scoring and decision rules are here. Both agent arms get the same problem, tools, model version, checker and budget, with the collaboration mode locked to autonomous, and the checker and its acceptance rule are frozen before either runs. Token use is recorded for every agent in each arm, by type: input, cached and output.

**Calibration go-on rule (Pilot B, tier 1).** The calibration pass shows whether the framework runs end to end, whether the cells leave room for improvement under the budget, and whether coordination earned its cost. Proceed to tier 2 if the coordinated arm produces better checked designs or reaches the same designs with less compute. If no setup improves any cell, recalibrate the cells or the budget first.

**Preregister before tier 2:**

- **Pair.** One repetition: both agent arms on the same cells, starting designs, budgets and solver seeds. Each arm starts every repetition with a fresh context and a fresh ledger.
- **Cell score.** Blocks saved: the starting size minus the best verified size at the end of the budget.
- **Pair win.** The coordinated arm wins a pair if its sum, over cells, of blocks saved divided by starting size is strictly greater than the single agent's. Ties count against it.
- **Number of pairs.** 8. The coordinated setup helps if it wins at least 7. For 8 independent, fair pairs, the chance of 7 or more wins is 9/256, about 0.035.
- **Third baseline.** The standalone solver's score per cell, reported alongside both arms.
- **Semantic-search trigger.** The missed-duplicate threshold.

| Measure | How to record it |
| --- | --- |
| Outcome | Best verified block count per cell. Secondary: tokens and CPU time to the first improvement. |
| Review yield | Distinct reproducible defects found before acceptance, deduplicated by root cause, with the stage that caught each |
| Search yield | Unique routes attempted, repeated dead ends, missed duplicates and limitations established with replayable evidence. Verified outcomes are counted separately from candidates. |
| Pivots | Branch targets opened, why, the budget spent on each and what came of it |
| Cost and attribution | Model and tool versions, human messages to agents, tokens and CPU by role, and run IDs for each claim, counterexample and repair |

**Decision rule.** If the budget cannot cover 8 pairs, report the runs as case studies, not as a comparison. Coordination may not win at matched budgets; one study found that single agents match or beat multi-agent systems under equal thinking-token budgets. [13][s13] That outcome is a result and is reported as one. If the coordinated setup helps, rerun with one feature removed, such as the failure ledger or blind review, with its own preregistered pairs. The August run was a single reported case. Its agent count and token use are observations, and these pilots test whether the same design helps on new problems.

## Sources

1. [Anthropic research summary][s1]
2. [How the two-thirds argument was found][s2]: sections 1 and 3 to 11 cover task isolation, the failure ledger, referee briefs and recovery.
3. [Annotated E2 and E2-pairs transcripts][s3]: original briefs and selected logs, with some tool activity summarized and infrastructure details redacted.
4. [Revised research paper][s4]: Theorem 1.1 and the proof of the final bounds.
5. [Anthropic's concise proof note][s5]
6. [Anthropic formal-math repository][s6]: the zeta23 Lean project.
7. [cyoda-go][s7]
8. [More than five-twelfths of the zeros of ζ are on the critical line][s8]: Pratt, Robles, Zaharescu and Zeindler.
9. [Zeta zeros on the critical line][s9]: Goldston and Suriajaya, summarizing the 41.7% and 40.7% bounds.
10. [Exactly-once semantics in Apache Kafka][s10]
11. [Covering design (Wikipedia)][s11]
12. [The covering number C(12, 6, 4) is 41][s12]
13. [Single-agent and multi-agent systems under equal thinking-token budgets][s13]: Tran and Kiela.

[s1]: https://www.anthropic.com/research/riemann-zeta
[s2]: https://assets.claude.com/d7f3ecf1d01392d887f8bc974ca187e2a121b1ed.pdf
[s3]: https://assets.claude.com/8a0d1add3c637b858a9a181e98c40e9548c3f44f.pdf
[s4]: https://assets.claude.com/95c246936988e43127bc6b2ceb7077c1dad2d68e.pdf
[s5]: https://assets.claude.com/23455459f8832d06bb175cc0f88d019aed962ef8.pdf
[s6]: https://github.com/anthropics/formal-math
[s7]: https://pkg.go.dev/github.com/cyoda-platform/cyoda-go
[s8]: https://eprints.lancs.ac.uk/id/eprint/139205
[s9]: https://arxiv.org/abs/2511.20059
[s10]: https://www.confluent.io/blog/exactly-once-semantics-are-possible-heres-how-apache-kafka-does-it/
[s11]: https://en.wikipedia.org/wiki/Covering_design
[s12]: https://arxiv.org/abs/2607.23766
[s13]: https://arxiv.org/abs/2604.02460
