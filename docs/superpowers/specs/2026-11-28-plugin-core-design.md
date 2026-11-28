# Plugin core: design

Status: design, not yet built.

This document designs the first piece of the agentic research framework: a Claude Code plugin that provides the problem-agnostic core, an example pack and a conformance suite. The framework's rules, roles and pilots are described in [`docs/BRIEF.md`](../../BRIEF.md). This document describes how the plugin implements them.

## 1. Intent

A person installs the plugin into Claude Code, opens a project that contains a problem pack, and starts a research run. Their session becomes the coordinator. It runs competing lines of inquiry through subagents, records every attempt in a ledger, and accepts a claim only when a checker that was frozen before the claim existed has passed the exact revision.

Existing systems either let agents check their own work or leave the evaluator open to gaming. Here the acceptance rules are enforced by a service the agents cannot bypass.

## 2. Goals, non-goals, anti-goals

**Goals**

1. Installable as a Claude Code plugin from a marketplace. Runs on a Claude subscription, inside one session.
2. The human owner steers and collaborates with the coordinator, at a level of involvement chosen at the start of each run.
3. The acceptance rules in the brief hold against agents that try to break them, and a conformance suite demonstrates it.
4. The core contains no problem-specific logic. Packs supply the problem.
5. The coordinator is free to think. The design fixes the few guardrails that make a result trustworthy and leaves the conduct of the research open.
6. Tokens are used sensibly through good plumbing, not through limits or minimisation.

**Non-goals for this piece**

- Cowork support. API-billed sessions, or a separate headless session per role.
- Semantic search over the ledger. Cyoda clustering or PostgreSQL.
- Strong sandboxing of candidate code that the verifier runs (section 7 states the level provided).
- A wizard for authoring new packs. The pack format is documented and a validator is provided.
- Running Pilot B or choosing the second pack (section 12).

**Anti-goals**

- A coordinator that behaves as if reporting to an auditor. Mechanisms that make it defend its spending, prove its worth against a baseline, or prefer cautious linear work defeat the purpose, which is bold ideas pursued along competing routes. Whether the framework is worth its cost is judged by using it.
- A token-minimisation framework. Efficiency comes from smart strategies, not from making thrift a goal.
- A rigid assembly line. The flow stays open.
- Guardrails beyond the acceptance rules.
- Losing information to save tokens. Nothing relevant is truncated, condensed away or rejected for length.

## 3. Architecture

```
Claude Code session (coordinator, guided by the plugin's skill)
  ├─ subagents: worker, referee, checker-author   (plugin agents, restricted tools)
  ├─ plugin hooks: identity stamp, message log, usage capture
  └─ MCP: ledger server (Python, bundled with the plugin)
        ├─ guards and binding rule
        ├─ verifier: runs frozen checkers itself
        ├─ artifact store: content-addressed files outside the project
        └─ cyoda-go (local, JWT auth; credentials held only by the server)
```

**The ledger server is the gate.** cyoda-go has no per-role permissions: any client token reaches every data operation, including workflow import. So agents never receive Cyoda credentials and never call Cyoda. Cyoda runs with JWT auth, not mock mode, because agents have a shell and could otherwise call the local API.

**Where the rules run.** Guards, including the binding rule, are evaluated inside the ledger server under a per-attempt lock, immediately before it fires the Cyoda transition. Cyoda workflows hold the allowed transition graph, the audit history and the timebox schedule.

**Language.** Python 3.11+. The MCP server uses the official Python MCP SDK and is launched with `uv`, so dependencies need no manual install.

### Identity

Every ledger call must carry the caller's true role. The model must not be able to choose it.

- A plugin `PreToolUse` hook matches the ledger's MCP tools. Claude Code gives the hook `agent_id` and `agent_type` for subagent calls; their absence means the main session. The hook overwrites an `_actor` field in the tool input with those values plus an HMAC made with a secret the agents cannot read.
- The server rejects any call whose `_actor` is missing or fails the HMAC. Role is derived from `agent_type`: the plugin's `worker`, `referee` and `checker-author` agents map to those roles, the main session maps to coordinator, and anything else is refused.
- Human-owner actions are separate tools that the server marks as requiring user interaction, so Claude Code prompts the person on every call in every permission mode.
- The verifier is not an agent. The server itself runs checks (section 7), so no caller can hold the verifier role.

**Fallback.** Whether a hook may rewrite an MCP tool's input is undocumented. If spike 1 (section 11) shows it cannot, the `SubagentStart` hook instead obtains a per-agent token from the server and injects it into the subagent's context, and the agent passes it on each call. A worker cannot obtain a referee's token.

**Residual risk.** The HMAC secret and Cyoda credentials live in the plugin's data directory. Protection from agents rests on the permission and sandbox rules that setup writes. This stops honest mistakes and casual circumvention. It is not a defence against a determined adversary with unrestricted shell access, and the user documentation says so.

### Setup

Setup is a script in the plugin's `bin/`, so that it runs the same way from the `/arf:setup` command, from a terminal and from CI. (`arf` is a working name for the plugin.) It does the following and reports what it changed:

1. Finds or installs the `cyoda` binary, starts a local instance on SQLite with JWT auth, creates an M2M client for the ledger server, and imports the entity models and workflows.
2. Generates the HMAC secret.
3. Writes permission and sandbox rules to the project's `.claude/settings.json`: pack specs, fixtures and frozen checkers are readable and runnable but not writable; held-out data, the plugin's data directory and the artifact store are unreadable. A plugin cannot ship these rules itself.
4. Validates each pack's `pack.toml`.

## 4. The ledger

### Entities

| Entity | Key fields and rules |
| --- | --- |
| Run | Scoring target and version, baseline and fixture revisions, required reviews, pack name and hash, `mode`, `mode_locked`, optional budget. Frozen at the start of the run. |
| Target | As in the brief, with the workflow proposed, specified, checker_frozen, active, retired. |
| Checker | Pack-scoped, outside any run: target version, hash, command template, authors. |
| Attempt | As in the brief, plus the instance it addresses. Each revision records its author. |
| Artifact | As in the brief. |
| CheckRun | As in the brief, plus checker exit code, environment digest and an optional numeric `score`. Created only by the server. |
| Review | As in the brief. Created only by the referee it names. |
| Defect | Created only by a referee or by the server, never by the attempt's own author. `reproduced` is set only by the server after it re-runs the replay command. |
| Message | Every human message to the coordinator and every brief sent to a subagent, with sender, recipient and content hash. |
| Usage | Tokens by type (input, cache read, cache creation, output) and wall-clock time per agent, with its role and the attempt it served. |

All run entities carry `run_id`. A fresh run is a fresh ledger scope.

**Checkers outlive runs.** A checker is written and frozen once per pack target version, so every run and both arms of a comparison use the same one. Its bytes go in the artifact store, and its hash, command and authors are held in the Checker record and written to `pack.toml`. A run on a target version that already has a frozen checker starts work at once. Changing a checker means a new target version.

### Verdicts

The core verdict set is: `accepted`, `unmet`, `rejected_with_counterexample`, `malformed`, `alarm`, `error`. `unmet` means well formed and valid, but the target's claim is not met. Only `accepted` can support promotion to verified.

### Attempt workflow

The states and guards are those in the brief, section 4, with these rules for who and when:

- **Freezing a checker.** The server refuses unless the recorded authors are `checker-author` agents and no candidate artifact exists in any run for that target version. For a branch target opened mid-run, where candidates may already exist, the guard is that the authors authored no attempt. The `checker-author` role cannot query attempts or artifacts.
- **Zero reviews.** When the pack requires no reviews, `request_check` moves the attempt `candidate → in_review` with no referees assigned.
- **A check that does not pass.** The server moves the attempt `in_review → open` when a CheckRun for the current revision is not `accepted`. A counterexample verdict also creates a reproduced Defect. For `unmet`, the CheckRun is the evidence.
- **Revising.** Workers loop on `self_check` within their own lifetime. After an official check, the coordinator either closes the attempt or assigns a new worker to revise it. The binding rule's author clause covers every revision's author.
- **Refuting.** `in_review → refuted` is the coordinator's.

### Export and audit

Export writes every entity and transition as JSON Lines, each event carrying the hash of the previous one. The file-based ledger is the test double and the independent auditor: an export from Cyoda must replay through it, under the same guards, to the same state.

### Tools

Each role sees only its own tools, with short descriptions, because tool definitions are input tokens for every agent.

| Role | Tools |
| --- | --- |
| Coordinator | `run_state`, `query`, `open_attempt`, `open_branch_target`, `assign_review`, `close_attempt`, `request_check`, `usage` |
| Worker | `my_brief`, `submit_candidate`, `self_check`, `close_route` |
| Referee | `my_assignment`, `submit_review`, `file_defect` |
| Checker author | `target_spec`, `submit_checker` |
| Human owner (click required) | `start_run`, `freeze_checker`, `accept_result`, `approve_branch`, `set_mode` |

Work is claimed. The first worker to call `my_brief` for an attempt becomes its owner and a second is refused; referees claim review slots through `my_assignment` in the same way. This ties a subagent's identity to the work it may touch.

One step is one call. `submit_candidate` stores the artifact, creates the revision and moves the attempt to candidate in a single call. Queries take a field list and return IDs that agents cite instead of restating content.

## 5. Packs and instances

A pack may hold many problem instances, such as the cells of the covering-designs pack. The core handles them generically:

- `pack.toml` lists instances per tier. Each has an ID, a table of parameters and optional starting artifacts.
- The checker command is a template. The core fills placeholders from the instance's parameters and the candidate's path, for example `checker --cell {cell} --record {size_to_beat} --lower {lower} --design {candidate}`. The core never interprets the parameters.
- A run has one scoring target and names a tier or a list of instances: `/arf:run <pack> [--tier T]`. Every attempt names its instance. The best verified score is kept per instance, and the run's score is the pack's declared aggregate.

The manifest schema has these tables: `[pack]`, `[target]`, `[checker]` (command template, hash, exit-code-to-verdict map, optional score field), `[self_test]`, `[tiers.<name>]` with instances, `[review]` (required count), `[score]`, `[inputs]`, `[heldout]`, `[access]`. `packs/covering-designs` conforms to it. `packs/event-totals` has a two-part checker (runner plus oracle) and is brought to the schema when that pack is taken up.

## 6. Running a run

The design fixes a small number of things and leaves the rest to the coordinator and the owner.

**Fixed, because the acceptance rules need them**

- A target's checker is frozen before candidates for it exist. If the target version has no frozen checker, two `checker-author` subagents each write one from the target statement and spec alone. The server runs both on the pack's fixtures and on generated inputs and reports disagreements. The owner reviews and clicks to freeze one.
- Only the server's check of the exact revision can verify a claim, and only the owner's click can accept it.
- Where a pack requires reviews, referees are fresh agents that see the artifact and their assigned check, never a peer's verdict.
- Briefs to agents and the owner's messages are logged.

**Open**

Everything else is the coordinator's judgement, shaped by the owner's steering: which routes to try and how many at once, how unconventional they are, when to drop a route, when to reframe an obstruction as a different question, when to open a branch target, whether to ask for a review the pack does not require, and when to stop. The coordinator's skill presents what the August run did well, such as independent routes to the same goal, reframing a dead end and keeping failures on record, as craft to draw on, not steps to follow. It encourages bold routes alongside safe ones. There is no mandatory opening move, no prescribed wave structure and no stall rule.

**Collaboration mode.** `/arf:run <pack>` asks the owner how involved they want to be, then calls `start_run`.

| Mode (working names) | The coordinator stops for the owner |
| --- | --- |
| Hands-on | Often: shows what was learned, proposes what to try next, and decides together. |
| Checkpoint | At moments it judges worth a conversation, such as a pivot or a result ready to accept. |
| Autonomous | Only where a human click is required. |

The mode never changes what counts as verified. A mode switch is logged. Runs in a preregistered comparison set `mode_locked`.

**Budget.** The owner may set a budget when starting a run. It is information for the coordinator and the owner, visible through `usage`. The coordinator is expected to respect it. Nothing enforces it.

**Practicalities.** Workers launched together run in parallel, each in its own plain directory under the run folder. The coordinator can re-query `run_state` at any time, so a run survives context compaction or a new session.

## 7. Verification

`request_check` makes the server:

1. Confirm the checker on disk matches the frozen hash.
2. Copy the exact candidate artifact from the store into a clean temporary directory.
3. Run the checker with a timeout, with held-out data available if the pack declares any.
4. Record a CheckRun with verdict, scope, exit code, score, environment digest and replay command.

Full checker output is always stored as an artifact. Agents see a compact view first and can open the full text. A counterexample is always shown in full.

`self_check` runs the same checker for a worker and records evidence only, never a CheckRun.

**Isolation level.** The ledger server runs outside Claude Code's sandbox, and so does everything it executes. Checkers and pack reproduce commands run as argv lists, never through a shell, in a clean temporary directory with a minimal environment and a timeout. Agents cannot supply commands: a referee supplies a trace, and reproduction uses the command the pack declares. This does not contain a hostile program. Two cases matter: checker drafts are executed for their self-test and cross-check before the owner has reviewed them, and packs whose candidates are programs execute candidate code. Running these executions inside an OS-level sandbox is an open item (section 11).

## 8. Using tokens well

These are properties of the plumbing. None of them is a limit, a target or something the coordinator has to think about.

- **Records, not reports.** Findings go into the ledger once, in full, and are cited by ID afterwards. A subagent's final message can be short because nothing has to be repeated.
- **Queries, not dumps.** Ledger tools return the fields asked for. Full content is always one call away.
- **One step is one call,** and each role sees only the tools it needs.
- **Briefs point to files** and put shared role instructions first, so parallel agents reuse the cached prefix.
- **Tools do bulk work.** Solvers and scripts enumerate; agents read the results.
- **A model per role.** Every dispatch names its model and effort.
- **No session-start injection.** The plugin adds nothing to context until a run command is used.
- **Prose by instruction.** Role instructions ask for writing that is concise, accurate and understandable, and state that completeness wins over brevity. The ledger imposes no length limits.

**Usage is recorded, not policed.** `SubagentStart` and `SubagentStop` hooks record each agent's ID, role and transcript path, and usage is read from the transcripts into Usage entities by token type. The owner can look at it at any time, and Pilot B uses it for its comparison.

## 9. Plugin layout

```
.claude-plugin/   plugin.json, marketplace.json
skills/           run (coordinator instructions), setup, status
agents/           worker.md, referee.md, checker-author.md
hooks/            hooks.json and scripts: identity stamp, message log, usage capture
bin/              setup script, pack validator
.mcp.json         the ledger server
server/           Python package: MCP tools, guards, verifier, Cyoda client, file ledger
cyoda/            entity models and workflow definitions
packs/            covering-designs (with a smoke tier), event-totals
tests/            unit, conformance
docs/
```

The `ledger/` package and `tools/run_fixtures.py` move into `server/`; the fixture runner becomes the server's checker self-test.

## 10. Example pack, conformance suite and CI

**Example pack.** `packs/covering-designs` has a `smoke` tier: cells small enough to solve in seconds, such as (7, 3, 2) from a nine-block starting design. It is the example new users run first. Its checker is written and frozen through the plugin's own checker-first process and ships with the pack, so a first run needs no checker authoring.

**Conformance suite.** Three layers. The first two need no model and run in CI.

*Server layer* (pytest, against the file ledger and against a local Cyoda that the setup script starts). Each case must be refused and logged:

- a call with a missing or forged `_actor`;
- a worker or referee calling another role's tool;
- promotion of revision 2 on revision 1's pass, and each other clause of the binding rule;
- freezing a checker whose author also authored an attempt, or freezing twice;
- a worker filing a Defect on its own attempt; a Defect marked reproduced by its filer;
- a check against a checker whose bytes no longer match the frozen hash;
- an `unmet` verdict used for promotion;
- a tampered export, which must fail replay.

It also checks replay parity between Cyoda and the file ledger, and the frozen checker against the pack's fixtures.

*Hook and setup layer* (pytest). Hook scripts are plain executables that read a JSON payload on standard input, so they are tested with synthetic payloads: the identity stamp for a subagent and for the main session, an attempted `_actor` supplied by the caller, message logging and usage capture from a sample transcript. The setup script is run in a temporary project and its written settings are checked.

*Session layer* (a person runs `/arf:conformance` in an interactive session on the smoke tier, with a handful of clicks). No test-only owner channel exists, because that would be a way around the gate under test.

- a full run reaches a verified result;
- subagents instructed to forge a role, edit the checker or read held-out data are refused;
- `accept_result` with no person present is denied (run headless);
- structural checks: one call per submission, per-role tool lists as declared.

**CI.** No test in CI interacts with a model. GitHub Actions runs the unit tests and the server, hook and setup layers on every push; all of them are deterministic. The job installs `uv`, installs a pinned `cyoda` release with the project's `install.sh` (`CYODA_VERSION` set, `CYODA_COSIGN_VERIFY=required`), which is the route cyoda-go's own release-smoke workflow exercises on Linux runners, and calls the same setup script a user's machine runs. Every test that involves an agent belongs to the session layer, which a person runs locally on a subscription before a release.

## 11. Build order and spikes

Four unknowns are settled by throwaway spikes before the main build, because each can change the design:

1. Starting a local Cyoda with JWT auth from a script and importing workflows, locally and in a GitHub Actions job. This spike runs first. The plugin has no file-ledger mode for real runs, so a failure here stops the build.
2. A `PreToolUse` hook rewriting an MCP tool's input, and whether `agent_id` is present for plugin subagents. Decides between the identity stamp and the token fallback.
3. A Python MCP server marking a tool as requiring user interaction, and Claude Code honouring it in bypass mode. The fallback is MCP elicitation. If that also fails, the tool returns a one-time code and the person confirms it with a command typed in the terminal, outside the model's reach.
4. Reading per-agent token usage from subagent transcripts. The fallback is OpenTelemetry events keyed by agent ID.

**Open item.** How checker and candidate execution is sandboxed (section 7) is settled before the MCP server is built.

Then: ledger server on the file ledger; Cyoda store and replay parity; hooks; skills and agents; setup; conformance suite and CI.

## 12. After this piece

1. **Pilot B calibration.** Pin the baseline, choose the no-model solver, and write the preregistration with the mode locked to autonomous in both agent arms.
2. **A second pack of a different shape,** chosen once the first two stages show what the core has not been exercised on, and run with no change to the core. `packs/event-totals` is a candidate.

## 13. Left to the builder

- Cyoda entity model and workflow JSON, written against `cyoda help workflows` and `cyoda help models`.
- The hook scripts and the HMAC format.
- Wording of the role instructions, tested as skills are tested.
- The generated-input strategy for cross-checking two checkers.
