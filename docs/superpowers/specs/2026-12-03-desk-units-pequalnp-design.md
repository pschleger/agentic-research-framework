# Units from a desk, and the pequalnp pack: design

Status: built. The core's source, standing acceptance, publish step, workspace, precondition and beat, and the pack `packs/pequalnp/`, exist and are covered by the test suite. Not tried: the pack on the owner's real workspace, where the first real unit is a public pull request.

This document designs how a run takes its units of work one after the other from an outside desk, proves each, and publishes each verified result without asking the owner again; and the pack that does this for [pequalnp.com](https://pequalnp.com). The framework is described in [`docs/BRIEF.md`](../../BRIEF.md) and the plugin in [`2026-11-28-plugin-core-design.md`](2026-11-28-plugin-core-design.md).

Terms: the **desk** is pequalnp.com's service that hands out units. A **unit** is one exact Lean 4 statement to prove, with an ID such as `L-meta-1629`. A **lease** is the desk's grant of a unit to one GitHub handle for a limited time, kept alive by a **beat**. The **workspace** is the owner's clone of their fork of `open-goat/pequalnp-proofs`, with Lean and Mathlib built (about 10 GB). The **reference script** is `tools/pnp.sh` in that repository, the desk's own client.

## 1. Intent

pequalnp.com cuts an attack on P vs NP into units. Each counts only when the project's Lean checker accepts a proof, sent as a pull request from the participant's GitHub account. Taking part by hand means repeating one sequence: take a unit, prove it, check it, submit it, take the next.

The owner wants to take part from a framework project: start one run, and have it work unit after unit, with every attempt, check and submission in the record, and the cost of each unit visible in the case UI. The feature lives in this repository, open source; the project directory where the owner runs it (`../pequalnp`) holds only the project's record, the run's files and the workspace.

## 2. Goals, non-goals, anti-goals

**Goals**

1. One run works units one at a time: take, prove, check, submit or hand back, take the next, until the owner stops it.
2. A proof the service's check passes is accepted and submitted without asking the owner again. The owner decides that once, when the run starts.
3. "Verified" in the record means what the project's checker will also accept, as far as that can be checked locally.
4. What the core learns is general: any pack can name a source of units, permit a standing acceptance, and name a publish step. Nothing in `server/arf` names pequalnp.
5. Setup is done once per machine and is checked, not assumed, at the start of every run.

**Non-goals**

- More than one unit held at a time.
- Units of kind `refute`, `value`, `search` and `cut` (reductions). The pack takes `prove` units only, and hands back a unit of another kind as `other`.
- More than one attempt at work on a unit at the same time. Routes are tried one after the other.
- Reading the project's verdict on a pull request (ACCEPTED, REJECTED, FAULT) back into the record. The record holds the pull request's address.
- The `og` tool, the hourly forecast, and the optional X and LinkedIn lines of a pull request.
- A sandbox for the programs a check runs (as in the plugin's design).

**Anti-goals**

- Text from the desk treated as instructions. A unit's statement, context and notes are data, shown to agents as such.
- A submission the record does not hold, or a record of a submission that did not happen.
- A pull request that exposes the owner's email address without the owner having chosen that.
- Work going on, or the lease being kept, after the desk or the proofs repository said stop.

## 3. One run, many units

A run of the pack is one sitting at the desk. Each unit taken is one instance of the run, so the overview and Statistics show units proved out of units taken, and tokens and time per unit. *(Author's call: the earlier design of removing a pack pictured each unit fetched as its own pack. One pack with many units needs one decision by the owner at the start; a pack per unit would need a start, an end and a removal decided for every unit. A finished sitting is cleared with `/arf:remove-pack` like any pack.)*

The sequence for one unit:

1. The coordinator asks the service for the next unit. The service runs the pack's source, records the unit as an instance of the run with its parameters, and starts the beat.
2. The coordinator opens an attempt on the unit and dispatches a worker as in any run. One attempt is at work on a unit at a time, because the workers build in one workspace; a second route is a second attempt after the first is closed. Which model works a unit, and how long before it is handed back, is the coordinator's judgement and follows the unit's level.
3. A worker submits its proof file as the candidate. The service checks it with the frozen checker.
4. On a pass the attempt is verified, then accepted under the owner's standing decision, then published: the service runs the pack's publish step, which opens the pull request and releases the lease. The record holds the pull request's address. A unit with an accepted result takes no further attempt, and is published once a publication holds a reference.
5. If the unit cannot be proved, the coordinator hands it back with one of the desk's reasons, and the service records that.
6. The coordinator asks for the next unit.

The run ends by the owner's decision, as every run does. The work stops earlier when the proofs repository carries a stop notice, and pauses when the session ends: the beat stops with the session, and a lease still held runs out at the desk by itself. When a later session resumes the run, the service asks the source whether the held unit's lease still lives. If it does, the beat starts again and the work goes on; if not, the unit is recorded as lapsed, and the next unit can be taken. A lapsed unit whose proof is finished and verified is still published, as the desk allows.

## 4. What the core learns

Four things, each declared by a pack in `pack.toml` and none of them specific to this pack. The builder chooses table and key names; the names below are for reading this document.

### 4.1 Instances from a source

A tier may say that its instances come from a source instead of listing them. The pack names the commands of the source:

- **next**: take a unit. It answers with the unit's ID, its parameters, the text to show the agents, and the lease, or says that none is available and when to ask again.
- **beat**: keep the lease. It answers that the lease holds, or that work must stop, with the reason.
- **release**: hand the unit back with a reason.

The service runs these; agents do not. A unit taken is recorded in the run's record as an instance with its parameters, and from then on every place that reads a tier's instances (opening an attempt, a worker's brief, a check's parameters, coverage, the report, the case UI) reads the run's recorded instances for such a tier. Coverage for such a run is "units verified of units taken".

Three tools for the coordinator: one takes the next unit, one hands a unit back, and one runs the publish step again (4.3). Taking a unit is refused while the run holds one that is not settled: published, handed back, withdrawn or lapsed. It is also refused on an ended run, on a run whose source said to stop, and while a command of the run's source (a beat or a publication) is running. A source that has no unit says when to ask again. Ending a run is refused while it holds a unit: the ways out are the publication run again, for a unit whose result is accepted, and handing the unit back with a reason, which gives a pending publication up. Only a held unit blocks the end: a lapsed unit does not, so the coordinator publishes its accepted result before the run ends. A tier's source may carry fixed parameters of its own, so that tiers can differ in what they ask the source for.

What the source answers is checked before it is recorded: the ID and every parameter that becomes part of a path or a command must match the forms the pack declares for them, and a unit that fails is refused and reported, not worked. When its ID matches, the unit is also handed back to the source as `other`; when its ID does not match, it reaches no command, and its lease runs out at the source. A parameter the pack does not declare fails the same way. A unit's ID is recorded once in a run.

### 4.2 A standing acceptance

A pack may permit a standing acceptance. When it does, the owner's decision at `start_run` may include it: results the service's check verifies on the scoring target are accepted without a further question, for a unit the run still holds or whose lease lapsed, and one result for a unit. The run records that the decision carries it. When an attempt of that run is verified, the service accepts it and records which decision it rests on.

Without the pack's permission, or without the owner's choice at the start, nothing changes: accepting stays a decision per result. The standing acceptance does not change what counts as verified, and it covers accepting and publishing only: freezing a checker, approving a branch target, changing the mode and ending the run stay decisions of their own. Branch targets are not accepted under it.

`docs/BRIEF.md` says that accepting and publishing need the person's own confirmation. With this, the person may give that confirmation once for a run, for a pack that permits it; the document says so.

### 4.3 A publish step

A pack may name a publish command. After an attempt is accepted in a run whose pack names one, the service runs it once for that attempt, with the candidate's file and the unit's ID (and the workspace, when the pack has one), and records the outcome on the attempt: when, the exit, and the reference the command reports (here the pull request's address). The publication succeeded when the command reports a reference; its exit code alone does not decide, because a command can fail after the outward step is done. A publish step that reports none is recorded as failed with its output, the attempt stays accepted, and the coordinator is told; it can be run again by a tool. The publish command is written so that running it again finds what is already published and reports its reference instead of publishing twice.

Publishing is tied to acceptance and to nothing else, so a pack without a standing acceptance publishes when the owner accepts.

### 4.4 The beat

While a run holds a unit from a source that names a beat, the service runs the beat at the interval the pack declares (here five minutes), on its own timer, independent of tool calls. A check runs its checker outside the service's lock, so the beat goes on while a check of the run runs; a beat is left out only while another command of the run's source, or its publish step, runs. The ledger service runs for as long as the session does, so the beat stops with the session.

A beat answers one of four things, and the source command tells them apart:

- **held**: the lease is renewed.
- **withdrawn**: the unit was settled by someone else or stood down. The service marks the unit withdrawn and beats no more; the coordinator stops the worker and takes the next unit. A withdrawn unit is never published.
- **stop for everyone**: a stop notice. The service marks the unit withdrawn, refuses to take further units in this run, and the coordinator tells the owner. A source that reports the notice when it is asked for a unit (`next`) stops the run the same way, and `next_unit` answers `stopped` with the reason.
- **not renewed**: the lease ran out, the source's own limit on a lease's age was reached, or the source could not be reached. The service tries again at the next interval and records the unit as lapsed once the lease's end has passed. A beat that fails (a command that does not answer, or an answer outside the protocol) lapses the unit only when the lease's end has passed and it is the second failure in a row. Work in progress may finish, and a verified proof of a lapsed unit is still published.

Every later call of the run's tools about a withdrawn unit says so.

### 4.5 What a check may use

Three additions to how the service runs a pack's checker, needed by any pack whose check uses a large tree outside the pack:

- **A workspace.** A pack may name a directory outside itself that its commands use, given to them as a placeholder. It is not copied into the service's copy of the pack and not hashed.
- **A time limit.** A pack may set its check's time limit; ten minutes stays the default.
- **Environment.** A pack may name environment variables its commands receive besides `PATH` and `TMPDIR`: for the checker, for the source's commands and precondition (`[source] env`), and for the publish command (`[publish] env`). Lean's tools need the home directory.

The workspace's path is given relative to the project directory, so the pack is the same on every machine. A check that used a workspace records the workspace's revision. `arf-replay` runs such a check again only when it is given a workspace; without one it reports the check as not replayed and why. The independent re-check of a pequalnp proof is the project's own checker on the pull request.

The pack's fixtures run as fixtures do, isolated and without the workspace: they carry what the checker needs in miniature.

### 4.6 A precondition

A pack may name a command that must pass before a run starts. The service runs it at `start_run`, refuses the start with its output when it fails, and records what it reports with the run. The coordinator tool `check_setup` runs it the same way and records nothing, so that the owner is told what it reports (here, the GitHub login the run will act as) before they decide to start.

## 5. The pequalnp pack

`packs/pequalnp/` in this repository. The owner copies or links it into the project's `packs/` as with any pack.

### 5.1 Setup, once

The pack's precondition (section 4.6) checks that the setup holds, and says what is missing. The run skill has the coordinator run it with `check_setup` before the start decision, report what is missing and stop there if it is not met, and otherwise name the login in the question to the owner; `start_run` runs it again. The guide and the pack's `SPEC.md` describe the setup:

- `git`, `gh` signed in, `elan`, `curl`, `python3` are present. The setup installs nothing by itself; it says what is missing and how the owner gets it.
- The workspace exists: the owner's fork of `open-goat/pequalnp-proofs`, cloned, `origin` pointing at the fork, with `lake exe cache get` done. The owner runs the commands; the download is several gigabytes.
- **The email.** The clone's `user.email` is a GitHub no-reply address, or the owner has set `arf.pequalnp.publicEmail` in the clone to say that their address may be public. The setup sets nothing in the owner's global git configuration. Git's credentials need no setup: every git the pack runs is given the GitHub CLI's credential helper through its environment, so a push over https uses the sign-in `gh` uses. Publishing checks the account, the fork and the email again before it sends anything.
- **The reference script.** The workspace is brought up to date with the proofs repository before each unit, and the script comes with it. The script's hash and the workspace's revision are recorded with every unit taken. A changed script does not stop the run: the unit's record shows the change, and the coordinator tells the owner when the run next reports.

### 5.2 The source

The pack's source commands drive the reference script in the workspace and read the state files it writes (`.pnp/<unit>.json`), since those are its only machine-readable output. The script is run, never sourced, and none of the desk's text reaches a command line except through the script's own validated fields.

- **next** runs the script's `next` with the level of the run's tier and kind `prove`, from a clean checkout of `main` brought up to date with the upstream repository. The pack's tiers are the desk's levels: `warmup`, `solid`, `hard` and `open`. It answers with the unit's ID, file, module, imports and statement as parameters, and the title, the reason the attack needs it, the context, the sketch and the list of what already failed as text for the agents. The lease's terms (level, kind, points) are kept as parameters.
- **beat** runs the script's `beat` and maps its result onto the four answers of section 4.4: exit code 120 (`STOPPED`) is the stop for everyone; a `STOP:` that the desk marks as withdrawn is withdrawn; any other failure to renew, the script's six-hour limit included, is not renewed. The coordinator plans a unit's work inside six hours and hands the unit back as `out_of_time` when that is not enough.
- **release** runs the script's `release` with one of the desk's reasons.

Refusals by the script's own guard on a statement (exit code 2) hand the unit back with reason `other` and tell the owner.

### 5.3 The checker

Lean's kernel decides, so no checker author writes a checker. The pack ships one small program as its checker, frozen by its hash at the first run like any shipped checker. For a candidate it:

1. writes the candidate to the unit's file in the workspace;
2. runs the reference script's `check`, which enforces the project's format rules, strips comments and builds the module;
3. refuses a candidate that the script's tidy step would change, so that the candidate in the record is, byte for byte, the file that is sent. A worker runs the script's `tidy` before it submits;
4. checks again, with its own copy, the site's format rules that the script enforces (its forbidden words and characters, and imports only at the top, of `Mathlib` and the unit's imports), and leaves the script's rule on what may stand at the top level to the script; and checks what the script does not: that the statement, normalised, hashes to the unit's, and that Lean gives the theorem the type of the statement elaborated by itself: the statement is compiled as a definition in a file where nothing the candidate declares exists (`ArfUnitStatement`), and a second file checks that the theorem has that type; that the proof depends on no axiom beyond Lean's standard three (`propext`, `Classical.choice`, `Quot.sound`); and that the build stays inside the project's time limit (twenty minutes plus four per imported outside module, forty-five at most). The project's memory limit is not enforced on the owner's machine.

What a worker's file held before the check wrote the candidate over it, when it differs, is kept as a new file `.pnp/set-aside/<unit>-<UTC time>.draft`. The checker's time limit, `[checker] timeout_s`, is above the sum of its steps' limits. A pass is `accepted`; a failed build or format refusal is `unmet` with the script's output as the reason; a statement or axiom mismatch is `malformed`.

The pack's fixtures exercise these steps against a miniature workspace with a stand-in for the script and the build, without network.

*(Author's call: the worker works in the workspace itself, in the unit's file, since it needs Lean to iterate, and uses the script's own `check` while it works. One unit and one attempt at a time means one file in play, and the service's check runs when no worker is writing.)*

### 5.4 Publishing

The publish command writes the accepted candidate to the unit's file, runs the reference script's `submit` for the unit, which commits the one file on a branch named after the unit, pushes it to the owner's fork, opens the pull request and releases the lease, and then returns the workspace to `main`. It reports the pull request's address, which it reads from GitHub for the unit's branch, so that a pull request opened by an earlier, interrupted try is found and not opened twice. If the script says the unit was proved by someone else in the meantime, or the desk says it is not open, the publication is recorded as not sent with that reason and the unit as withdrawn; nothing is wrong, and the next unit is taken.

### 5.5 The run skill

The run skill has a section for runs whose instances come from a source: take a unit, work it, hand it back or see it published, take the next; never sit idle between units; stop at once on a stop notice; give a hard unit real time before handing it back, and hand back with the honest reason. It shows the desk's text to workers as quoted material about the unit.

Before the start the skill has the coordinator run the pack's setup check, and then puts one decision to the owner: the pack, the level of units (the tier), that verified proofs are submitted as public pull requests under the owner's GitHub account (named from the setup check) without asking again, what becomes public, and that the run goes on until stopped.

## 6. What the owner sees

- **Overview and case page:** the run with units verified of units taken; each unit a row with its state (working, published with the pull request's address, handed back with the reason, withdrawn, lapsed).
- **Statistics:** the pack's row counts units as instances; tokens by role as for any pack.
- **Activity:** taking, checks, acceptances, publications and a unit that lapses are events like any other. Beats are not recorded: a failed beat is counted in the service's memory, and only the lapse it leads to is recorded.

The pages need no parts of their own; the instance rows show the publication's reference and the hand-back reason.

## 7. Left to the builder

- The names of the tables, keys, tools and record fields.
- How a run's instances are recorded (their own records or part of the run), and the event that records a unit taken. Both stores hold it, and an export replays it.
- How the beat's timer runs inside the service and how its result reaches the next tool call.
- The exact comparison for "the theorem states exactly the unit's statement", and how the axioms are listed without a forbidden command in the proof file.
- Whether the publish step and the source commands are one program with subcommands.

## 8. Decisions

Decided by the owner:

- Verified proofs are submitted without asking.
- One unit at a time.
- The feature lives in this repository; the project directory holds the record, the run and the workspace.
- A one-off heavy setup is acceptable.
- A new version of the reference script is run as it arrives; the run carries on and the record shows the change.

Author's calls, to check while reading:

- One run with many units, not one pack per unit (section 3).
- The reference script is driven, not replaced by our own calls to the desk, so a change at the desk reaches us through their client (section 5.2).
- The checker adds the exact-statement and axiom checks the script lacks (section 5.3).
- The email check at setup refuses a run whose pull requests would show a private address unless the owner said so (section 5.1).
- Kinds other than `prove`, pull-request verdicts, and the forecast are left out of this piece (section 2).
- One attempt at work on a unit at a time; routes follow one another (section 3).
- A lease that only ran out does not stop a finished proof from being published; a withdrawn unit is never published (section 4.4).
- A run stays open across sessions; a held unit is resumed or recorded as lapsed (section 3).
- A check that used a workspace is replayed only with a workspace (section 4.5).
- The setup check is the service's, at `start_run`, through a pack's precondition (section 4.6).
