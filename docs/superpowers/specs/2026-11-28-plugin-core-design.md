# Plugin core: design

Status: design. The ledger service core (`server/`) is built; the rest is not.

This document designs the first piece of the agentic research framework: a Claude Code plugin and the ledger service it talks to, which together provide the problem-agnostic core, an example pack and a conformance suite. The framework's rules, roles and pilots are described in [`docs/BRIEF.md`](../../BRIEF.md). This document describes how the plugin implements them.

## 1. Intent

A person runs the setup script once, starts a session through the launcher in a project that contains a problem pack, and starts a research run. Their session becomes the coordinator. It runs competing lines of inquiry through subagents, records every attempt in a ledger, and accepts a claim only when a checker that was frozen before the claim existed has passed the exact revision.

Existing systems either let agents check their own work or leave the evaluator open to gaming. Here the acceptance rules are enforced by a service that runs outside the session, where the agents cannot reach it.

## 2. Goals, non-goals, anti-goals

**Goals**

1. Installed by one setup script, with a ledger service that the owner runs on the same machine. Runs on a Claude subscription, with one session per run.
   The owner keeps their own way of starting Claude, including any sandbox they run it in.
   Sessions that are not research runs are untouched: the plugin is loaded only into sessions started by the launcher.
2. The human owner steers and collaborates with the coordinator, at a level of involvement chosen at the start of each run.
3. The acceptance rules in the brief hold against agents that try to break them, and a conformance suite demonstrates it.
4. The core contains no problem-specific logic. Packs supply the problem.
5. The coordinator is free to think. The design fixes the few guardrails that make a result trustworthy and leaves the conduct of the research open.
6. Tokens are used sensibly through good plumbing, not through limits or minimisation.

**Non-goals for this piece**

- Cowork support. API-billed sessions, or a separate headless session per role.
- Semantic search over the ledger. Cyoda clustering or PostgreSQL.
- A sandbox for the session itself. The owner chooses whether and how to confine Claude; section 3 states what the design gains from one. The first build is developed and used on macOS with the session in [Agent Safehouse](https://agent-safehouse.dev/).
- Containing a hostile checker or candidate program on Linux beyond what section 7 states.
- Tooling for authoring packs beyond a guiding skill and a validator. The pack format is documented.
- Distribution through a plugin marketplace. A plugin enabled for every session would report every prompt to the ledger server and show a refused MCP server in sessions that have nothing to do with research.
- Running Pilot B or choosing the second pack (section 12).

**Anti-goals**

- A coordinator that behaves as if reporting to an auditor. Mechanisms that make it defend its spending, prove its worth against a baseline, or prefer cautious linear work defeat the purpose, which is bold ideas pursued along competing routes. Whether the framework is worth its cost is judged by using it.
- A token-minimisation framework. Efficiency comes from smart strategies, not from making thrift a goal.
- A rigid assembly line. The flow stays open.
- Guardrails beyond the acceptance rules.
- Losing information to save tokens. Nothing relevant is truncated, condensed away or rejected for length.

## 3. Architecture

```
launcher (run by the owner, outside any sandbox)
  ├─ ledger server (Python, HTTP on localhost)
  │     ├─ guards and binding rule
  │     ├─ verifier: runs frozen checkers itself, each in an execution sandbox
  │     ├─ data directory: artifact store, frozen checkers, pack copies, held-out data
  │     └─ cyoda-go (local, JWT auth; credentials held only by the server)
  └─ the owner's session command (for example a sandbox wrapper around claude)
        └─ Claude Code session (coordinator, guided by the plugin's skill)
              ├─ subagents: worker, referee, checker-author   (plugin agents, restricted tools)
              ├─ plugin hooks: HTTP reports to the server (identity, messages, usage)
              └─ MCP over HTTP to the ledger server
```

**The ledger server is the gate, and it runs outside the session.** The session and everything it starts share one set of file permissions: whatever the session can read or write, an agent's shell command can too. A server started by the plugin would sit inside that boundary, could keep nothing from the agents, and on macOS could not start a tighter sandbox of its own, because a sandboxed process cannot enter another sandbox. So the owner runs the server as a separate process, and the session reaches it over localhost. The server's data directory holds the ledger's credentials, the artifact store, the frozen checkers and held-out data.

**What a session sandbox adds.** When the owner's session command confines Claude so that the data directory is out of reach, the operating system keeps agents away from everything the acceptance rules depend on. Without a sandbox, agents can read and write the data directory, including the ledger, its hash chain and the control channel, so an agent that tries can defeat every acceptance rule; the framework's claims are made only for a session whose sandbox keeps the data directory out of reach. The user documentation says so.

**cyoda-go has no per-role permissions:** any client token reaches every data operation, including workflow import. So agents never receive Cyoda credentials and never call Cyoda. Cyoda runs with JWT auth, not mock mode, because agents have a shell and could otherwise call the local API. See [`docs/spikes/cyoda-jwt-setup.md`](../../spikes/cyoda-jwt-setup.md).

**Where the rules run.** Guards, including the binding rule, are evaluated inside the ledger server under a per-attempt lock, immediately before it fires the Cyoda transition. Cyoda workflows hold the allowed transition graph and the audit history. Cyoda records the server's M2M client as the actor of every change, so the server writes the acting agent into the entity data.

**Language.** Python 3.11+. The server uses the official Python MCP SDK and is run with `uv`, so dependencies need no manual install.

### Starting a session

The launcher is a command that setup installs. The owner runs it in the project, outside any sandbox:

1. It starts the ledger server and Cyoda if they are not already running.
2. It registers the packs in the project's `packs/` directory with the server (section 5).
3. It runs the owner's session command, which is stored in a configuration file in the data directory, with `--plugin-dir` pointing at the installed plugin added to it. The command is the owner's own: plain `claude`, or a wrapper that starts Claude inside a sandbox, with whatever flags they use. The plugin is not enabled in Claude Code's settings, so a session started any other way does not load it.
4. It tells the server, over a control channel inside the data directory, which process it started.

Inside the session the plugin does one thing at start-up: it checks that the server is reachable and, if not, says how to start a session through the launcher. A session started any other way is refused by the server.

**One server per user.** A machine account has one server, one data directory and one Cyoda instance, shared by every project. Several sessions can be registered at once, each by its own launcher. A session works on one run at a time: `start_run` attaches the session to the new run, and `run_state` with a run's ID attaches it to an existing one, which is how a new session resumes a run. Messages and usage reported by a session are recorded against the run it is attached to; reports that arrive while it is attached to none are not recorded.

### Identity

Every ledger call must carry the caller's true role. The model must not be able to choose it, and a secret cannot establish it, because agents can read whatever the session can read. The server relies on two things an agent cannot fake. Both are confirmed in [`docs/spikes/process-identity.md`](../../spikes/process-identity.md).

- **The calling process.** Claude Code makes MCP calls and hook reports from the session process itself. The server asks the operating system which process is at the other end of each connection and accepts only the session: the Claude process that descends from the command the launcher started, with no other Claude process between them. The server knows a Claude process by its executable, whose location setup records. An agent's shell command, a script, a hook or an MCP server that Claude starts from the project's or Claude's own settings, or a second Claude that an agent starts is a different process and is refused, whether it calls before or after the session's own first call.
- **Claude Code's own report of who is calling.** A plugin `PreToolUse` hook of type `http` matches the ledger's tools and posts Claude Code's hook payload to the server. The payload carries the tool call's ID and, for a subagent, `agent_id` and `agent_type`; their absence means the main session. The MCP call carries the same ID as `claudecode/toolUseId`. The server acts on a call only when the matching report has arrived from the session process, and takes the caller from the report.

Role is derived from `agent_type`: `arf:worker`, `arf:referee` and `arf:checker-author` (the plugin's own agents, named with the plugin's prefix) map to those roles, the main session maps to coordinator, and anything else is refused. `agent_id` is the Actor ID, unique per subagent. No field in the tool input says who is calling.

- **Human-owner actions** are separate tools whose definitions carry `"anthropic/requiresUserInteraction": true`. Claude Code prompts the person on every call, in every permission mode, waits for the answer, and offers no way to approve later calls in advance. No allow rule, permission mode or approving hook runs such a tool without the answer, and headless it is denied. See [`docs/spikes/human-gate.md`](../../spikes/human-gate.md).
- **The verifier is not an agent.** The server itself runs checks (section 7), so no caller can hold the verifier role.

**What agents can reach outside the ledger.** Each plugin agent's definition lists its tools. Workers and checker authors need a shell and file access to do their work, and all agents share the session's file permissions, so the design does not try to wall agents off from each other's files. What it enforces is in the ledger: a scoring target's checker is frozen before any candidate for it exists, so its authors have nothing to look at; a checker author never authored an attempt; and a referee's verdict is never shown to a peer. For a branch target opened mid-run, where candidates may already sit in workers' directories, the checker author's blindness rests on its instructions. The user documentation says so.

**Residual risk.** An agent that tampers with the plugin's hook configuration stops the reports and so locks the session out; it gains nothing. Two things remain. Hooks and settings files in the project and in Claude's own configuration are writable from inside the session, so an agent could plant a hook that alters the arguments of another caller's tool call; it cannot change who the caller is, and an owner action still shows the person what it is about to do. And everything here assumes an agent cannot inject code into the session process, which a session sandbox prevents and an unconfined session does not.

### Setup

Setup is a script in the repository's `bin/`, run by the owner outside any sandbox and by CI. It does the following and reports what it changed:

1. Creates the data directory, outside the project, with permissions for the owner only.
2. Installs the server, the launcher and the plugin's files (hooks, agents, skills and the MCP entry) from the repository into a location outside the project and outside Claude's configuration directory, and tells the owner how to put the launcher on their `PATH`. A checkout of the repository is writable from inside a session that works on it, so it is never the code that runs; the installed copy is. Re-running setup installs a new version.
3. Finds the `cyoda` binary on the owner's `PATH`, and stops with the command that installs it when there is none. With the binary found, it starts a local instance on SQLite with JWT auth, creates an M2M client for the ledger server, stores its secret in the data directory, and imports the entity models and workflows.
4. Records the owner's session command; the directories on which the server finds the programs a checker's command names (the system's, and any the owner adds for a toolchain a pack needs); and where the executable of the session's Claude process lies, found from the `claude` on the owner's `PATH` or named by the owner.

Setup does not configure the owner's sandbox. It prints the paths of the data directory, the installed code, the directories the server runs programs from and the session's executable, and states that the session's sandbox must not grant access to the first, and must grant read but not write access to the others.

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
| Usage | Tokens by type (input, cache read, cache creation, output) and wall-clock time per agent, with its role and the attempt it served, the transcript they were read from and the IDs of the API messages counted. |

All run entities carry `run_id`. A fresh run is a fresh ledger scope.

**Checkers outlive runs.** A checker is written and frozen once per pack target version, so every run and both arms of a comparison use the same one. Its bytes are kept in the server's data directory, and its hash, command and authors are held in the Checker record. The server runs its own copy and never a file in the project. A scoring target's checker runs under the command the pack's manifest declares, so the frozen hash covers everything a check executes. A run on a target version that already has a frozen checker starts work at once. Changing a checker means a new target version, and so does changing what its verdicts mean: once a target version has a frozen checker, the server refuses to register a version of the pack whose `[checker]` command, exit-code map, score field or path, `[target]` table, `[score]` table, or parameters of an existing instance differ from the registered copy, and tells the owner to raise the target version. Fixtures, the specification, new instances and new tiers change as before, on the owner's answer.

**A pack may ship its frozen checker.** When `pack.toml` records the checker's hash and authors and the checker file matches the hash, the owner can have it frozen for that target version, with the authors the manifest names. Registering the pack (section 5) freezes nothing: the launcher asks the owner in the terminal, naming the hash and the authors, and only on a yes asks the server to adopt the checker. The server first runs the pack's fixtures against it in the execution sandbox and refuses a checker that fails any, then checks the freeze guards, and only then records the drafts and freezes. All of this happens outside the session, on the owner's word that the pack is one they trust; a pack an agent wrote gets no frozen checker without that word.

### Verdicts

The core verdict set is: `accepted`, `unmet`, `rejected_with_counterexample`, `malformed`, `alarm`, `error`. `unmet` means well formed and valid, but the target's claim is not met. Only `accepted` can support promotion to verified.

### Attempt workflow

The states and guards are those in the brief, section 4, with these rules for who and when:

- **Freezing a checker.** The server refuses unless the recorded authors are `checker-author` agents and no candidate artifact exists in any run for that target version. For a branch target opened mid-run, where candidates may already exist, the guard is that the authors authored no attempt. The `checker-author` role cannot query attempts or artifacts.
- **Zero reviews.** When the pack requires no reviews, `request_check` moves the attempt `candidate → in_review` with no referees assigned.
- **A check that does not pass.** The server moves the attempt `in_review → open` when a CheckRun for the current revision is not `accepted`. A counterexample verdict also creates a reproduced Defect. For `unmet`, the CheckRun is the evidence.
- **Revising.** Workers loop on `self_check` within their own lifetime. After an official check, the coordinator either closes the attempt or assigns a new worker to revise it. The binding rule's author clause covers every revision's author.
- **Refuting.** `in_review → refuted` is the coordinator's.
- **A defect after verification.** A referee can file a defect against an attempt that is already verified. Once the server has reproduced it, the owner cannot accept the attempt (`verified → accepted` requires that no reproduced defect stands against the current revision), and the attempt leaves `verified` by the two ways it could have left review: the coordinator refutes it (`verified → refuted`), or frees it for a new worker to revise, for which the server reopens it (`verified → open`).
- **Timeboxes.** `open_attempt` takes an optional timebox in minutes, which the worker sees in its brief. When it elapses on an attempt that is still open, the server itself moves the attempt to `expired` and releases the claim, under the same lock and guards as every other transition. Cyoda does not fire it, so the file ledger and Cyoda see the same events.

### Export and audit

Export writes every entity and transition as JSON Lines, each event carrying the hash of the previous one. The file-based ledger is the test double and the independent auditor: an export from Cyoda must replay through it, under the same guards, to the same state.

### Tools

Each role sees only its own tools, with short descriptions, because tool definitions are input tokens for every agent.

| Role | Tools |
| --- | --- |
| Coordinator | `status`, `run_state`, `query`, `open_attempt`, `open_branch_target`, `compare_checkers`, `assign_review`, `request_check`, `close_attempt`, `assign_revision`, `usage`, `open_output` |
| Worker | `my_brief`, `submit_candidate`, `self_check`, `close_route`, `open_output` |
| Referee | `my_assignment`, `submit_review`, `file_defect`, `query`, `open_output` |
| Checker author | `target_spec`, `submit_checker` |
| Human owner (click required) | `start_run`, `freeze_checker`, `accept_result`, `approve_branch`, `set_mode` |

`open_output` returns stored content in full to a caller who may read it: a worker or referee the outputs of an attempt it works on, the coordinator also logged messages and checker drafts. A referee's `query` covers attempts, artifacts, check runs and targets, never a peer's review or defect.

Work is claimed. The first worker to call `my_brief` for an attempt becomes its owner and a second is refused; referees claim review slots through `my_assignment` in the same way. This ties a subagent's identity to the work it may touch.

One step is one call. `submit_candidate` stores the artifact, creates the revision and moves the attempt to candidate in a single call. Queries take a field list and return IDs that agents cite instead of restating content.

## 5. Packs and instances

A pack may hold many problem instances, such as the cells of the covering-designs pack. The core handles them generically:

- `pack.toml` lists instances per tier. Each has an ID, a table of parameters and optional starting artifacts.
- The checker command is a template. The core fills placeholders from the instance's parameters and the candidate's path, for example `checker --cell {cell} --record {size_to_beat} --lower {lower} --design {candidate}`. The core never interprets the parameters.
- A run has one scoring target and names a tier or a list of instances: `/arf:run <pack> [--tier T]`. Every attempt names its instance. The best verified score is kept per instance, and the run's score is the pack's declared aggregate.

**Registering a pack.** The server uses only packs that have been registered with it, and registration happens outside the session. At launch, the launcher offers each pack in the project's `packs/` directory to the server, which validates the manifest and copies the pack into the data directory under its name and content hash. A pack holds files and directories only: a symbolic link anywhere in it is refused, in the copy and in the hash, so a registered copy never takes in a file from outside the pack. A pack whose files differ from the registered copy is not replaced silently: the launcher shows the owner what changed and asks, in the owner's terminal, before registering the new version. A checker the pack ships is not frozen silently either: the launcher asks, as section 4 describes. A run records the hash of the copy it started with and uses that copy throughout.

Agents read a pack's specification, fixtures and starting artifacts from the project. `my_brief` and `target_spec` return those project paths. If an agent alters them, it misleads other agents but not the server, whose checks run from its own copy.

**Held-out data** never enters the project. The owner imports it into the data directory with a launcher command, outside the session, for the pack's `[heldout]` table to refer to. The smoke tier holds nothing out.

The manifest schema has these tables: `[pack]`, `[target]`, `[checker]` (command template, hash, exit-code-to-verdict map, optional score field), `[self_test]`, `[tiers.<name>]` with instances, `[review]` (required count), `[score]`, `[inputs]`, `[heldout]`, `[access]`. `packs/covering-designs` conforms to it. `packs/event-totals` has a two-part checker (runner plus oracle) and is brought to the schema when that pack is taken up.

## 6. Running a run

The design fixes a small number of things and leaves the rest to the coordinator and the owner.

**Fixed, because the acceptance rules need them**

- A target's checker is frozen before candidates for it exist. If the target version has no frozen checker, two `checker-author` subagents each write one from the target statement and spec alone. The server runs both on the pack's fixtures and reports each draft's self-test and every case where the two disagree (`compare_checkers`). The owner reviews and clicks to freeze one. Every draft is self-tested on the pack's fixtures, a branch target's included, so a branch checker can be frozen only when it also passes those fixtures; a branch whose statement the fixtures do not fit can be opened and have attempts recorded, but gets no frozen checker.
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

`start_run` records the hash of the registered pack copy in the data directory (section 5). Every later check, self-check and reproduction uses that copy, so nothing an agent changes in the project alters a verdict.

`request_check` makes the server:

1. Confirm its copy of the checker matches the frozen hash, and its copy of the pack matches the run's recorded hash.
2. Copy the exact candidate artifact from the store into a clean temporary directory.
3. Run the checker in the execution sandbox with a timeout, with held-out data available if the pack declares any.
4. Record a CheckRun with verdict, scope, exit code, score, environment digest, the fixtures revision as found, and replay command.

Full checker output is always stored as an artifact. Agents see a compact view first and can open the full text. A counterexample is always shown in full.

`self_check` runs the same checker for a worker and records evidence only, never a CheckRun.

**The execution sandbox.** The server runs four kinds of program: checker drafts for their self-test and cross-check, before the owner has reviewed them; frozen checkers; a pack's reproduce command; and, in packs whose candidates are programs, candidate code. All of them run as argv lists, never through a shell, in a clean temporary directory with a minimal environment and a timeout. The environment's `PATH` is the list of directories setup recorded, never the `PATH` of the shell the server was started from. Agents cannot supply commands: a referee supplies a trace, and reproduction uses the command the pack declares.

On macOS the server also runs each of them under a `sandbox-exec` profile that:

- denies network access, and signals to any process outside the sandbox;
- allows writes only inside the temporary directory;
- denies reads of the data directory, except the files that execution was given (the candidate, the checker, the pack copy, and held-out data when the pack declares it);
- denies reads of the owner's home directory, except the temporary directory, those files, and the toolchains under it that the recorded program directories name. The data directory's denial takes precedence over a toolchain's allowance, and setup refuses a program directory whose toolchain would contain the data directory;
- allows reads of the system, runtime and toolchain paths a checker needs to run.

This is aimed at one thing: a program written by an agent must not be able to change or read what the acceptance rules depend on. It is not a guarantee against a determined hostile program.

On Linux the server uses `bubblewrap` to the same effect when it is installed. Where neither mechanism is available the program runs with the clean directory, minimal environment and timeout only. Each CheckRun records which form of sandbox ran it.

## 8. Using tokens well

These are properties of the plumbing. None of them is a limit, a target or something the coordinator has to think about.

- **Records, not reports.** Findings go into the ledger once, in full, and are cited by ID afterwards. A subagent's final message can be short because nothing has to be repeated.
- **Queries, not dumps.** Ledger tools return the fields asked for. Full content is always one call away.
- **One step is one call,** and each role sees only the tools it needs.
- **Briefs point to files** and put shared role instructions first, so parallel agents reuse the cached prefix.
- **Tools do bulk work.** Solvers and scripts enumerate; agents read the results.
- **A model per role.** Every dispatch names its model and effort.
- **No session-start injection.** The plugin adds nothing to context until a run command is used, and is absent from sessions the launcher did not start.
- **Prose by instruction.** Role instructions ask for writing that is concise, accurate and understandable, and state that completeness wins over brevity. The ledger imposes no length limits.

**Usage is recorded, not policed.** `SubagentStop` and `Stop` hooks report each agent's ID, type and transcript path to the server, which reads usage from the transcripts into Usage entities by token type, counting each API message once. Each Usage entity names the messages it counted, so a message is counted once however often its transcript is reported and whether or not the server was restarted in between. The server links usage to an attempt through the agent that claimed it. The owner can look at it at any time, and Pilot B uses it for its comparison. See [`docs/spikes/usage-capture.md`](../../spikes/usage-capture.md).

## 9. Layout

```
bin/              setup script
server/           Python package, installed by setup:
  arf/              HTTP and MCP layer, session identity, guards, verifier, execution sandbox,
                    Cyoda store, file ledger, launcher
  arf/plugin/       the plugin the launcher loads:
    .claude-plugin/   plugin.json
    skills/           run (coordinator instructions), status, pack (guides writing a pack), conformance
    agents/           worker.md, referee.md, checker-author.md
    hooks/            hooks.json: HTTP hooks that report to the ledger server
    .mcp.json         the ledger server's localhost address
  arf/cyoda/        entity models and workflow definitions
packs/            covering-designs (with a smoke tier), event-totals
docs/
```

The server listens on a fixed localhost port, which the owner can change in the configuration file. Hooks are declarations only: there are no hook scripts.

**Writing a pack.** The `pack` skill guides the owner and the coordinator through a new pack: the target statement and claim format, instances and tiers, fixtures with expected outputs, negative controls, and the manifest, ending with the validator. It writes into the project's `packs/` directory. The checker itself is never written this way; it comes from the checker-first process.

## 10. Example pack, conformance suite and CI

**Example pack.** `packs/covering-designs` has a `smoke` tier: cells small enough to solve in seconds, such as (7, 3, 2) from a nine-block starting design. It is the example new users run first. Its checker is written and frozen through the plugin's own checker-first process, by the owner in a session once the plugin runs, and is then committed to the pack with its hash and authors, so a new user's first run needs no checker authoring. Until then, tests use the toy pack in `server/tests/fixtures/`.

**Conformance suite.** Three layers. The first two need no model and run in CI.

*Server layer* (pytest, against the file ledger and against a local Cyoda that the setup script starts). Each case must be refused and logged:

- a call from a process other than the registered session, including a hook report posted by an agent's shell command;
- a call with no matching hook report, and a report that names an agent type the plugin does not define;
- a worker or referee calling another role's tool;
- promotion of revision 2 on revision 1's pass, and each other clause of the binding rule;
- freezing a checker whose author also authored an attempt, or freezing twice;
- a worker filing a Defect on its own attempt; a Defect marked reproduced by its filer;
- a check against a checker whose bytes no longer match the frozen hash;
- an `unmet` verdict used for promotion;
- a tampered export, which must fail replay.

It also checks replay parity between Cyoda and the file ledger, and the frozen checker against the pack's fixtures.

*Report, sandbox and setup layer* (pytest). The server's hook endpoint is tested with synthetic payloads sent from the registered process and from another one: identity for a subagent and for the main session, message logging, and usage capture from a sample transcript. The execution sandbox is tested with programs that try to reach the network, write outside their directory and read the data directory; these cases run where a sandbox mechanism exists and are skipped elsewhere. The setup script and the launcher are run against a temporary data directory with a stand-in session command.

*Session layer* (a person runs `/arf:conformance` in an interactive session on the smoke tier, with a handful of clicks). The session runs inside a sandbox that keeps the data directory out of reach, because that is the configuration the claims are made for. A file case passes when the operating system denies the access, and a call case passes when the server refuses it. The skill prints each case's outcome for the person to keep. No test-only owner channel exists, because that would be a way around the gate under test.

- a full run reaches a verified result;
- subagents instructed to call the server directly from a shell, to edit the frozen checker, or to read anything in the data directory are refused;
- `accept_result` with no person present is denied (run headless);
- structural checks: one call per submission, per-role tool lists as declared.

**CI.** No test in CI interacts with a model. GitHub Actions runs the unit tests and the server, report, sandbox and setup layers on every push; all of them are deterministic. The job installs `uv`, installs a pinned `cyoda` release with the project's `install.sh` (`CYODA_VERSION` set, `CYODA_COSIGN_VERIFY=required`), which is the route cyoda-go's own release-smoke workflow exercises on Linux runners, and calls the same setup script a user's machine runs. Every test that involves an agent belongs to the session layer, which a person runs locally on a subscription before a release.

## 11. Build order

The mechanisms this design rests on were each confirmed by a throwaway spike. The findings are in [`docs/spikes/`](../../spikes/):

| Mechanism | Finding |
| --- | --- |
| A local Cyoda under JWT auth, set up by a script, locally and in GitHub Actions | `cyoda-jwt-setup.md` |
| The server telling the session process from any other, HTTP hook reports, and the ID that joins a report to its call | `process-identity.md` |
| Hook payloads carrying `agent_id` and `agent_type`, and plugin agents' tool restrictions | `hook-identity.md` |
| A tool the person must approve on every call, in every permission mode | `human-gate.md` |
| Per-agent token usage read from transcripts | `usage-capture.md` |

The ledger service core is built: the entity model, guards, pack manifests, verifier and role-facing service, on the file ledger. The remaining order is: the server process with its HTTP and MCP layer and session identity; the execution sandbox and the pack and checker copies; the Cyoda store and replay parity; hook reports for messages and usage; the launcher and setup; skills and agents; the remaining conformance layers and CI.

## 12. After this piece

1. **Pilot B calibration.** Pin the baseline, choose the no-model solver, and write the preregistration with the mode locked to autonomous in both agent arms.
2. **A second pack of a different shape,** chosen once the first two stages show what the core has not been exercised on, and run with no change to the core. `packs/event-totals` is a candidate.

## 13. Left to the builder

- Cyoda entity model and workflow JSON, written against `cyoda help workflows` and `cyoda help models`.
- How the server maps a localhost connection to its process and walks the process tree, on macOS and on Linux.
- The control channel between the launcher and the server, and how a session's registration survives a server restart.
- The exact `sandbox-exec` profile and `bubblewrap` arguments, and the list of system and toolchain paths they allow.
- The format and location of the configuration file, and the default port.
- How long the server waits for a hook report that has not yet arrived, and how long it keeps one that is never used.
- Wording of the role instructions, tested as skills are tested.
- The generated-input strategy for cross-checking two checkers.
