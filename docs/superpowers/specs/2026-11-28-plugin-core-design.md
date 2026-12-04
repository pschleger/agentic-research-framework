# Plugin core: design

Status: built. The plugin described here exists and is covered by the test suite: the ledger service and its tools, the file and Cyoda stores, the hooks, the skills and agents, the verifier, replay and the report. Not yet done: the covering-designs pack's frozen smoke-tier checker and a first session with the owner (section 10), and bringing `packs/event-totals` to the manifest schema (section 5).

This document designs the first piece of the agentic research framework: a Claude Code plugin that provides the problem-agnostic core and an example pack. The framework's rules, roles and pilots are described in [`docs/BRIEF.md`](../../BRIEF.md). This document describes how the plugin implements them.

## 1. Intent

The framework exists to produce research results: new knowledge that holds up. A person switches the plugin on in a project that contains a problem pack, opens Claude Code as they always do, and starts a research run. Their session becomes the coordinator. It runs competing lines of inquiry through subagents, talks the work through with the person, and keeps a record of every attempt, so that a result comes with an account of how it was reached and a way to check it again.

Whatever a run produces is reviewed independently afterwards, by people who took no part in it. That review is the real test of a result. The framework's job is to help agents and the person get to results worth reviewing, and to leave the record a reviewer needs.

## 2. Goals, non-goals, anti-goals

**Goals**

1. **Agents can research.** Nothing stands between an idea and trying it. The coordinator is free to think; the design fixes only what makes a result checkable and leaves the conduct of the research open.
2. **The person and the coordinator collaborate in plain language.** Every decision that is the person's comes to them with what they need to make it: what the thing is, how the options differ, what was tested, and a recommendation.
3. **Results are repeatable and explainable.** Anyone can see what was tried, what failed and what passed, and can run again the check that passed a result. The explanation can be assembled after the fact from the record.
4. **One step to use.** The plugin is installed once and switched on per project. A run starts with `/arf:run`. Sessions in other projects are untouched.
5. The core contains no problem-specific logic. Packs supply the problem.
6. Tokens are used sensibly through good plumbing, not through limits or minimisation.

**Non-goals for this piece**

- Defending the ledger against an agent that sets out to cheat. Results are reviewed independently, so an agent gains nothing by making a check pass that should not; the instructions say so plainly (section 6), and the design does not build barriers against it. The rules below guard against the ordinary failure, an agent fooling itself, not against attack.
- A launcher, a separate server process to run, a sandbox for the programs a check runs, or approval steps outside the session.
- Cowork support. API-billed sessions, or a separate headless session per role.
- Semantic search over the ledger.
- Tooling for authoring packs beyond a guiding skill and a validator.
- Running Pilot B or choosing the second pack (section 11).

**Anti-goals**

- Ceremony. Anything the person must operate before or during a run — a command to run first, a path to protect, a prompt that does not help them decide — needs a reason that serves the three goals above.
- A coordinator that behaves as if reporting to an auditor. Mechanisms that make it defend its spending, prove its worth against a baseline, or prefer cautious linear work defeat the purpose, which is bold ideas pursued along competing routes.
- A token-minimisation framework. Efficiency comes from smart strategies, not from making thrift a goal.
- A rigid assembly line. The flow stays open.
- Losing information to save tokens. Nothing relevant is truncated, condensed away or rejected for length.

## 3. Architecture

```
Claude Code session in a research project (coordinator, guided by the plugin's skills)
  ├─ subagents: worker, referee, checker-author   (plugin agents, each with its own tools)
  ├─ plugin hooks: who is calling (role stamp); the person's messages and agents' usage (inbox)
  └─ MCP (stdio): the ledger service, started by the plugin with the session
        ├─ the workflow rules and the binding rule
        ├─ verifier: runs frozen checkers itself
        └─ the run record, in the project's .arf/ directory
              ├─ ledger: a local cyoda-go when it is installed, a plain event log otherwise
              ├─ artifacts: every candidate, checker, output and trace, by content hash
              └─ packs: the copy of each pack that a run was started with
```

**Everything runs inside the session.** The plugin's manifest, `.claude-plugin/plugin.json`, declares the ledger service as a stdio MCP server (`mcpServers`), so Claude Code starts it when the session starts, and it stops with the session. The person runs nothing else. If they run Claude Code in a sandbox, the service runs inside it too.

**The record lives with the work.** The service keeps the run record in `.arf/` at the project root (`${CLAUDE_PROJECT_DIR}`): the ledger, the artifacts and the pack copies. Moving or archiving the project takes its record along. `.arf/` is not committed by default; an export is the thing to share (section 7).

**The ledger is in Cyoda when Cyoda is there.** If the `cyoda` binary is on `PATH`, the service provisions and runs a local cyoda-go instance under `.arf/cyoda/`, as [`docs/ledger-cyoda.md`](../../ledger-cyoda.md) describes, and keeps the event log and one entity per record there, with large content chunked into edge messages. Otherwise it keeps the same event log in a file. `status` says which. Both replay to the same state.

**One session per project at a time.** The service takes a lock in `.arf/`; a second session in the same project is told that another session holds the project's ledger. A run survives across sessions: a new session attaches to it with `run_state`. The owner's messages are recorded from the moment the session starts or resumes a run. After an interruption, such as a restart of the ledger service, the coordinator's next call that works on the run, through the run, one of its attempts or one of its branch targets, attaches the session again, and the messages sent before that call are recorded with it.

**Language.** Python 3.11+, the official Python MCP SDK, run with `uv` so dependencies need no manual install. The service's environment is kept in the plugin's data directory (`${CLAUDE_PLUGIN_DATA}`).

### Roles

Each ledger call carries the caller's role, so that a worker does not review its own work and a checker author does not see candidates by accident.

- A plugin `PreToolUse` hook matches the ledger's tools and writes an `_actor` field into the tool input from what Claude Code tells it: `agent_id` and `agent_type` for a subagent's call, and neither for the main session. The service reads the role from that field. See [`docs/spikes/hook-identity.md`](../../spikes/hook-identity.md).
- `arf:worker`, `arf:referee` and `arf:checker-author` map to those roles. The main session is the coordinator, and speaks for the owner when it carries out a decision the owner has made (section 6).
- Each plugin agent's definition lists the ledger tools of its role and no others.

This keeps honest agents in their lanes. It is not a barrier: a field in a tool call can be written by anything in the session, and the design accepts that.

### Install and use

1. Add the repository as a plugin marketplace and install the plugin for the project: `claude plugin marketplace add <repository>` once, then `claude plugin install arf@arf --scope local` in each research project (or `--scope project` to share the setting with collaborators).
2. Open Claude Code in the project and run `/arf:run <pack>`.

`claude --plugin-dir <checkout>` loads the plugin for a single session instead, which is how it is developed and tried.

## 4. The ledger

### Entities

| Entity | Key fields and rules |
| --- | --- |
| Run | Scoring target and version, baseline and fixture revisions, required reviews, pack name and hash, `mode`, `mode_locked`, optional budget. Frozen at the start of the run. A run is open until the owner ends it; its score is fixed at that point. A run started with the standing acceptance carries `standing_acceptance`, and a run that takes units from a source carries `stopped` once the source has said to stop. |
| Target | As in the brief, with the workflow proposed, checker_frozen, active: freezing its checker makes a target checker_frozen, and a branch target is active once its checker is frozen and the owner has approved it. |
| Checker | Pack-scoped, outside any run: target version, hash, command template, authors. |
| Attempt | As in the brief, plus the instance it addresses. Each revision records its author. For a pack with a publish step, the outcome of publishing (`publication`: when, the reference or none, the command's detail and exit). |
| Unit | A unit of work a run took from its pack's source: the source's ID for it, its parameters, its text, its lease, the source's revision, its state (`held`, `published`, `handed_back`, `withdrawn`, `lapsed`), the reason and who gave it. Created only by the service. A run holds one unit at a time, and takes a unit's ID once. |
| Artifact | As in the brief. |
| CheckRun | As in the brief, plus checker exit code, environment digest and an optional numeric `score`. Created only by the service. |
| Review | As in the brief. Created only by the referee it names. |
| Defect | Created only by a referee or by the service, never by the attempt's own author. `reproduced` is set only by the service after it re-runs the replay command. |
| Decision | Every decision the owner made: what was asked, the information shown, the options offered when the question was put as a choice (in order), the owner's answer exactly as given, and the action taken on it. |
| Message | Every message from the owner to the coordinator, and the brief of each attempt as the coordinator gives it to `open_attempt`, with sender, recipient and content hash. |
| Usage | Tokens by type (input, cache read, cache creation, output) and wall-clock time per agent, with its role and the attempt it served. |

All run entities carry `run_id`. A fresh run is a fresh ledger scope.

**Checkers outlive runs.** A checker is written and frozen once per pack target version, so every run uses the same one. Its bytes are kept in the artifact store, and its hash, command and authors are held in the Checker record. The service runs its stored copy. Changing a checker, or what its verdicts mean, means a new target version: once a target version has a frozen checker, a run cannot be started on a version of the pack whose `[checker]`, `[target]` or `[score]` tables, or the parameters of an existing instance, differ from the copy the checker was frozen under; the message says to raise the target version.

**A pack may ship its frozen checker.** When `pack.toml` records the checker's hash and authors and the checker file matches the hash, `start_run` records it as the frozen checker for that target version, after running the pack's fixtures against it, and says so in its reply.

### Verdicts

The core verdict set is: `accepted`, `unmet`, `rejected_with_counterexample`, `malformed`, `alarm`, `error`. `unmet` means well formed and valid, but the target's claim is not met. Only `accepted` can support promotion to verified.

### Attempt workflow

The states and guards are those in the brief, section 4, with these rules for who and when:

- **Freezing a checker.** The service refuses unless the drafts' authors are `checker-author` agents and no candidate exists in any run for that target version. For a branch target opened mid-run, where candidates may already exist, the guard is that the authors authored no attempt.
- **Zero reviews.** When the pack requires no reviews, `request_check` moves the attempt `candidate → in_review` with no referees assigned.
- **A check that does not pass.** The service moves the attempt `in_review → open` when a CheckRun for the current revision is not `accepted`. A counterexample verdict also creates a reproduced Defect. For `unmet`, the CheckRun is the evidence.
- **Revising.** Workers loop on `self_check` within their own lifetime. After an official check, the coordinator either closes the attempt or assigns a new worker to revise it. The binding rule's author clause covers every revision's author.
- **Refuting.** `in_review → refuted` is the coordinator's.
- **A defect after verification.** Once the service has reproduced a defect against a verified attempt, the attempt cannot be accepted, and it leaves `verified` by refutation or by being reopened for revision.
- **Timeboxes.** `open_attempt` takes an optional timebox in minutes, which the worker sees in its brief. The service expires an open attempt whose timebox has passed when it next handles a call.

### Export and audit

Export writes every event as JSON Lines, each carrying the time it was recorded (UTC) and the hash of the previous one, alongside the artifacts it refers to. The file-based ledger replays an export under the same rules to the same state, whichever store recorded it.

### Tools

Each role sees only its own tools, with short descriptions, because tool definitions are input tokens for every agent.

| Role | Tools |
| --- | --- |
| Coordinator | `status`, `run_state`, `query`, `open_attempt`, `open_branch_target`, `compare_checkers`, `assign_review`, `request_check`, `close_attempt`, `assign_revision`, `usage`, `open_output`, `export`, `report`, `removal_plan`, `next_unit`, `release_unit`, `publish_again`, `check_setup` |
| Coordinator, on the owner's decision | `start_run`, `freeze_checker`, `accept_result`, `approve_branch`, `set_mode`, `end_run`, `set_hidden`, `remove_pack` |
| Worker | `my_brief`, `submit_candidate`, `self_check`, `close_route`, `open_output` |
| Referee | `my_assignment`, `submit_review`, `file_defect`, `query`, `open_output` |
| Checker author | `target_spec`, `submit_checker` |

`next_unit` takes the next unit of a run whose tier takes its instances from the pack's source and records it as an instance of the run, or answers when to ask again; `release_unit` hands the held unit back with one of the pack's reasons; `publish_again` runs the pack's publish step again for an accepted result whose publication holds no reference. `check_setup` runs a pack's precondition as `start_run` does and records nothing, so that the question put to the owner can say what it reports (the account the pack acts as, for example). When the source says to stop instead of handing out a unit, `next_unit` answers `stopped` with its reason, as a beat's stop does, and the run takes no more units. `next_unit` and `release_unit` are refused on an ended run, `next_unit` also while the run holds a unit and on a run its source told to stop, and `end_run` is refused while the run holds a unit. A unit's text reaches agents marked as quoted material: `next_unit`, `run_state` and a worker's `my_brief` (as `source_text`) carry it so.

The eight tools that carry out an owner's decision take a `decision` argument: `question`, the question put to the owner; `answer`, the owner's reply exactly as given (the option chosen, or their own words); `shown`, what they were shown; and `options`, the choices offered, in order, when the question was put as a choice. The service stores it as a Decision record with the action; `remove_pack` records it in the removal's own event, since a Decision record would go with the pack. A call without a question and an answer, or with `options` that are not a list of strings, is refused with a message saying to ask the owner first.

`open_output` returns stored content in full to a caller who may read it: a worker or referee the outputs of an attempt it works on, the coordinator also logged messages and checker drafts. A referee's `query` covers attempts, artifacts, check runs and targets, never a peer's review or defect, so that reviews stay independent.

Work is claimed. The first worker to call `my_brief` for an attempt becomes its owner and a second is refused; referees claim review slots through `my_assignment` in the same way.

One step is one call. `submit_candidate` stores the artifact, creates the revision and moves the attempt to candidate in a single call. Queries take a field list and return IDs that agents cite instead of restating content.

## 5. Packs and instances

A pack may hold many problem instances, such as the cells of the covering-designs pack. The core handles them generically:

- `pack.toml` lists instances per tier. Each has an ID, a table of parameters and optional starting artifacts.
- The checker command is a template. The core fills placeholders from the instance's parameters and the candidate's path, for example `checker --cell {cell} --record {size_to_beat} --lower {lower} --design {candidate}`. The core never interprets the parameters.
- A run has one scoring target and names a tier or a list of instances: `/arf:run <pack> [--tier T]`. Every attempt names its instance. The best verified score is kept per instance, and the run's score is the pack's declared aggregate.

**Packs are read from the project.** The service finds packs under the project's `packs/` directory. `start_run` validates the pack and copies it into `.arf/packs/` under its name and content hash, and the run records that hash and uses that copy for every check, so a run's checks can be repeated against exactly the pack it ran on, whatever happens to the project's files afterwards. Nothing is asked of the owner.

**Held-out data.** A pack that holds data out names its location in `[heldout]`. The person keeps it where they choose and tells agents not to read it; the checker is given its path. The smoke tier holds nothing out.

The manifest schema has these tables: `[pack]`, `[target]`, `[checker]` (command template, hash, exit-code-to-verdict map, optional score field, optional authors), `[self_test]`, `[tiers.<name>]` with instances, `[review]` (required count), `[score]`, `[inputs]`, `[heldout]`, `[access]`, and the optional tables below. `packs/covering-designs` conforms to it. `packs/event-totals` has a two-part checker (runner plus oracle) and is brought to the schema when that pack is taken up.

**Optional tables.** A pack whose units of work come from an outside source, whose results the owner may accept once for a whole run, or whose commands need a tree outside the pack, declares it in optional tables, and the core names nothing of any problem in them:

- `[tiers.<name>] source = {...}` and `[source]`: a tier takes its instances from the source instead of listing them. `[source]` holds the `next`, `beat` and `release` commands the service runs, `beat_interval_s` (default 300), `timeout_s` (default 120), the `id` pattern, `[source.params]` with a pattern for each parameter a unit carries, the `reasons` a unit may be handed back with, and `env`. A unit whose ID or parameters do not match is refused before anything is recorded.
- `[acceptance]`: `standing = true` permits the owner to give a standing acceptance at `start_run`.
- `[publish]`: the `command` that publishes an accepted result, `timeout_s` (default 600) and `env`. It reports a reference; the publication succeeded when it does, whatever the exit code.
- `[workspace]`: a `path` relative to the project directory, and an optional `revision` command; the directory is given to commands as `{workspace}`, is not copied into the pack's copy, and its revision is recorded with each check. A unit carries the revision the source gave it.
- `[precondition]`: a `command` that must exit 0 with one JSON object when a run starts; the answer is recorded with the run, and `check_setup` runs it without starting anything.
- `[checker]` also takes `timeout_s` (default 600) and `env`.

The service runs every command of these tables as an argv list, with the environment names the table lists besides `PATH` and `TMPDIR`.

**Writing a pack.** The `pack` skill guides the owner and the coordinator through a new pack: the target statement and claim format, instances and tiers, fixtures with expected outputs, negative controls, and the manifest, ending with the validator. The checker itself is not written this way; it comes from the checker-first process in a run.

## 6. Running a run

The design fixes a small number of things and leaves the rest to the coordinator and the owner.

**Fixed, because a checkable result needs them**

- A target's checker is frozen before candidates for it exist. If the target version has no frozen checker, two `checker-author` subagents each write one from the target statement and spec alone. The service runs both on the pack's fixtures and reports each draft's self-test and every case where the two disagree. The owner decides which to freeze.
- Only the service's check of the exact revision can verify a claim, and only the owner's decision can accept it.
- Where a pack requires reviews, referees are fresh agents that see the artifact and their assigned check, never a peer's verdict.
- The owner's messages, the owner's decisions and the brief of each attempt are recorded. The brief recorded is the one given to `open_attempt`, so its substance belongs there; a referee's assigned check is recorded with its review slot. The prompt with which the coordinator dispatches an agent is not recorded: it names the ledger ID the agent works on and its directory, and the agent reads its brief, its assignment or the target's specification from the ledger.

**Open**

Everything else is the coordinator's judgement, shaped by the owner's steering: which routes to try and how many at once, how unconventional they are, when to drop a route, when to reframe an obstruction as a different question, when to open a branch target, whether to ask for a review the pack does not require, and when to stop. The coordinator's skill presents what the August run did well, such as independent routes to the same goal, reframing a dead end and keeping failures on record, as craft to draw on, not steps to follow. It encourages bold routes alongside safe ones. There is no mandatory opening move, no prescribed wave structure and no stall rule.

### Branch targets

When the work shows that a different question is the one worth answering, the coordinator opens a branch target: a special case, a weaker claim, a generalisation or a related question, with the reason. A branch is its own small problem, so it carries its own definition, which the coordinator writes into a directory it names in the run's folder, `runs/<run id>/branches/<name>/` (the target's ID does not exist until the branch is opened), and puts to the owner with the branch for approval:

- a short specification: the statement, and the format of a claim;
- the checker's command template and its exit codes, with their verdicts;
- a few fixtures, cases with their expected outcome, including one that must fail.

Checker authors for a branch work from that definition alone, and their drafts are tested on the branch's fixtures, not the pack's. A branch's checker belongs to the run that opened it. Branch results are recorded and verified like any other and are reported beside the run's score, never in it.

### The owner's decisions

Eight decisions are the owner's: starting a run, freezing a checker, accepting a result, approving a branch target, changing the collaboration mode, ending the run, hiding or showing an ended case, and removing a pack. The coordinator brings each to the owner as a question in plain language, and for each it gives what a person needs to decide:

- **what is being decided**, in a sentence, and what follows from each answer;
- **what each option is**: for a checker draft, its language and length, the approach it takes, and how to read it in full; for a result, the claim, the instance, the score and how it compares with what was known;
- **how the options differ**, in substance and not by identifier: where two checker drafts could disagree on inputs the fixtures do not cover, what the coordinator did to probe that, and what it found;
- **what was tested and how strong that evidence is**, including what was not tested;
- **the pack's own review checklist** for a checker, where its specification has one;
- **a recommendation and the reason for it**, with the uncertainty stated.

**The standing acceptance.** When the pack permits it (`[acceptance] standing = true`), the start decision may include it: the question put to the owner asks for it, and `start_run` takes `standing_acceptance` true only on their yes. The Run and the Decision record it. The service then accepts each result its check verifies on the scoring target, for a unit that is held or lapsed, and records the decision the acceptance rests on; a unit takes one accepted result, and a result on a branch target is not accepted this way. The acceptance covers accepting and publishing only: every other decision stays the owner's, each put as usual. Where a pack names a publish step, it runs after the acceptance, whether the service or the owner accepted.

Identifiers and hashes appear only as references beside this, never as the choice itself. The owner can answer in their own words, ask for more, or ask to see anything in full. The answer is recorded exactly as given, with the options offered, if any, as a Decision with the action taken on it (for a removal, in the removal's own event).

### Why the record matters

The shared part of every agent's instructions, and of the coordinator's skill, carries this paragraph:

> **Why the record matters.** Whatever this run produces will be reviewed independently, by people who took no part in it, working from the record you leave. A claim that passes here but does not hold up will fail there. So nothing is gained by getting a check to pass that should not pass: the only useful outcome is a result that is true, with a record that shows how it was reached. An honest account of what did not work is as useful to the next person as a success.

### Collaboration mode

`/arf:run <pack>` asks the owner how involved they want to be, then starts the run.

| Mode (working names) | The coordinator stops for the owner |
| --- | --- |
| Hands-on | Often: shows what was learned, proposes what to try next, and decides together. |
| Checkpoint | At moments it judges worth a conversation, such as a pivot or a result ready to accept. |
| Autonomous | Only for the owner's decisions. |

The mode never changes what counts as verified. A mode switch is recorded. Runs in a preregistered comparison set `mode_locked`.

**Starting, resuming and ending.** A project can hold several runs; a session works on one at a time. When the project has an open run, `/arf:run` offers to resume it before starting another. A run ends when the owner decides it has: `end_run` records the decision and fixes the run's score as the best verified results at that moment. An ended run can still be reported on, exported and replayed.

**Budget.** The owner may set a budget when starting a run. It is information for the coordinator and the owner, visible through `usage`. The coordinator is expected to respect it. Nothing enforces it.

**Practicalities.** Workers launched together run in parallel, each in its own plain directory under the run folder. The coordinator can re-query `run_state` at any time, so a run survives context compaction or a new session.

## 7. Verification, repeatability and explanation

`request_check` makes the service:

1. Take the exact candidate artifact from the store into a clean temporary directory.
2. Run the frozen checker from the store, under the command frozen with it, as an argv list with a timeout.
3. Record a CheckRun with verdict, scope, exit code, score, environment digest, the checker's hash, the pack copy's hash and the command.

Full checker output is always stored as an artifact. Agents see a compact view first and can open the full text. A counterexample is always shown in full. `self_check` runs the same checker for a worker and records evidence only, never a CheckRun: the content it was run on and the output, both stored as artifacts, with the output's Artifact record naming the content's hash as `candidate_sha256`. It returns the verdict, the score, a summary of the output and both hashes.

**Repeating a result.** A CheckRun names everything it ran: the candidate's hash, the checker's hash, the pack copy and the command. `arf-replay <export>` reads an export and its artifacts, runs every check again, and reports each one as reproduced or not, with the verdict then and now. It needs no ledger service, no Cyoda and no Claude: it is the tool a reviewer uses.

**Explaining a run.** `/arf:report` writes `REPORT.md` in the run's folder from the run's export: a compact, complete digest of the record, written for agents, such as the coordinator in a later session or a reviewer's agent. It gives each fact once, in headed sections of key-value lines, lists and tables: the run's terms; the owner's decisions, each with its question, what was shown, the options offered, the answer, the action and its time; the owner's messages; the checkers and their drafts; every event of each attempt in order, with the cause of each change of state; what was verified, with which check, and the coverage; the branch targets; the usage by role; and the commands that run each check again. Records are cited by their IDs and artifacts by their hashes, so anything can be looked up in the export. Text a participant wrote that a record holds, such as a question, a claim or a brief, is quoted in full; an artifact's text is quoted where the artifact is first named when it is up to 1,000 characters long, and is otherwise given by its size and a link to its file in the export. The coordinator adds an `## Account` of what happened and what was learned, in the same compact form. A person who wants an explanation asks the coordinator, who works from the report. It can be written at any time, including long after the run.

**Export.** `export` writes the run's event log and the artifacts it refers to into one directory in the project, which is what is shared with a reviewer or archived.

## 8. Using tokens well

These are properties of the plumbing. None of them is a limit, a target or something the coordinator has to think about.

- **Records, not reports.** Findings go into the ledger once, in full, and are cited by ID afterwards. A subagent's final message can be short because nothing has to be repeated.
- **Queries, not dumps.** Ledger tools return the fields asked for. Full content is always one call away.
- **One step is one call,** and each role sees only the tools it needs.
- **Briefs point to files** and put shared role instructions first, so parallel agents reuse the cached prefix.
- **Tools do bulk work.** Solvers and scripts enumerate; agents read the results.
- **A model per role.** Every dispatch names its model and effort.
- **No session-start injection.** No hook adds context, and the skills' instructions are loaded only when a command is used. The ledger's tool definitions and the plugin agents' descriptions are in context from the session's start, as every MCP server's tools and every plugin's agents are. The plugin is absent from projects where it is not switched on.
- **Written for agents.** What agents record and hand back, briefs, notes, evidence and final messages, is read by other agents, so the instructions ask for it precise and complete, in compact form: each fact once, IDs, hashes and paths cited instead of content restated, no narrative, and completeness over brevity. Only what is put to the owner is written for a person, in plain language. The ledger imposes no length limits.

**Usage is recorded, not policed.** `SubagentStop` and `Stop` hooks note each agent's ID, type and transcript path, and the service reads usage from the transcripts into Usage records by token type, counting each API message once. The hooks, and the one that hands over the owner's messages, write to an inbox in `.arf/` only while a ledger service serves the project; the service empties the inbox as it reads it, and the last service to leave the project empties what is left. The owner can look at it at any time, and Pilot B uses it for its comparison. See [`docs/spikes/usage-capture.md`](../../spikes/usage-capture.md).

## 9. Layout

The repository is the plugin.

```
.claude-plugin/   plugin.json, which declares the ledger service as the session's MCP server
                  (mcpServers), and marketplace.json
skills/           run (coordinator), status, pack, report
agents/           worker.md, referee.md, checker-author.md
hooks/            hooks.json and two small scripts: the role stamp, and the inbox for messages and usage
server/           Python package: the ledger, the workflow rules, packs, verifier, the service,
                  the MCP tools, the Cyoda store, replay
packs/            covering-designs (with a smoke tier), event-totals
docs/
```

## 10. Example pack, tests and CI

**Example pack.** `packs/covering-designs` has a `smoke` tier: cells small enough to solve in seconds. It is the example new users run first. Its checker is written and frozen through the plugin's own checker-first process, by the owner in a session, and is then committed to the pack with its hash and authors, so a new user's first run needs no checker authoring.

**Tests.** pytest, with no model, in CI on every push, on Linux and macOS:

- the ledger rules and the binding rule, on both stores, with replay parity between them: a later revision cannot be promoted on an earlier revision's pass, a check counts only with the frozen checker and the run's pack copy, and a result with a reproduced defect is not accepted;
- packs, the verifier, cross-checking and the service's tools, including that an owner's action without a recorded decision is refused;
- the role stamp and the inbox, with synthetic hook payloads;
- whole runs through the MCP tools on the toy pack, then export, replay and `arf-replay` reproducing every check;
- the report written from a recorded run.

**A first session.** The person installs the plugin in a scratch project with the toy pack and runs `/arf:run`. What is checked there is the experience: that the run starts in one step, that each decision is put to them understandably, that the run reaches a verified result, and that the report and the replay explain and reproduce it.

## 11. After this piece

1. **Pilot B calibration.** Pin the baseline, choose the no-model solver, and write the preregistration with the mode locked to autonomous in both agent arms. The single-agent arm, where one agent does the work a coordinator would hand to workers, needs a setting on the run that this piece does not build.
2. **A second pack of a different shape,** chosen once the first shows what the core has not been exercised on, and run with no change to the core. `packs/event-totals` is a candidate.

## 12. Left to the builder

- Cyoda entity model and workflow JSON, written against `cyoda help workflows` and `cyoda help models`.
- How the inbox is kept and drained, and the lock that keeps one session per project.
- The layout of `REPORT.md` and of the export directory.
- Wording of the role instructions and skills, tested as skills are tested.
- The generated-input strategy for probing where two checker drafts could disagree.
