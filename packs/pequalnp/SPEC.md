# pequalnp: proving the units of pequalnp.com

[pequalnp.com](https://pequalnp.com) cuts an attack on P vs NP into units of work. Its **desk** hands out one unit at a time to a GitHub account under a **lease**, kept alive by a **beat** every five minutes. A unit of kind `prove` is one exact Lean 4 statement with an ID such as `L-meta-1629`, a file (`lean/PEqualNP/Outside/L_meta_1629.lean`) and a module (`PEqualNP.Outside.L_meta_1629`). A proof counts when the project's own checker accepts it, sent as a pull request to `open-goat/pequalnp-proofs` from the participant's fork. The site's instructions are at `https://pequalnp.com/join.txt`; its client is `tools/pnp.sh` in the proofs repository (**the script**).

A run of this pack is one sitting at the desk: it takes a unit, works it, and either sees it published or hands it back, then takes the next, until the owner ends the run. The pack drives the script; it does not speak to the desk in its place, except for two read-only pages its beat reads (see The source).

## Setup, once

In the project directory:

- `workspace/pequalnp-proofs`: the owner's clone of their fork of `open-goat/pequalnp-proofs` (`gh repo fork open-goat/pequalnp-proofs --clone`), with `origin` pointing at the fork, and with Mathlib's build fetched (`lake exe cache get` in `lean/`, several gigabytes; `tools/pnp.sh setup` does this). This is the pack's workspace.
- `workspace/gh`, optional: a configuration directory of the GitHub CLI. When it exists, every program the pack runs (`gh`, `git`, the script) gets `GH_CONFIG_DIR` set to it, and so acts as the account signed in there (`GH_CONFIG_DIR=workspace/gh gh auth login`). Without it the default sign-in is used.
- `git`, `gh` (signed in), `elan` with `lake`, `curl`, `python3` and `bash` on the service's `PATH`.
- The clone's `user.email` is the account's GitHub no-reply address (`ID+LOGIN@users.noreply.github.com`, set in the clone: `git -C workspace/pequalnp-proofs config user.email ...`), unless the owner chose to make their address public: `git -C workspace/pequalnp-proofs config --local arf.pequalnp.publicEmail true`.

The pack installs nothing and changes no global git or gh configuration.

## What becomes public

Each accepted proof is sent without asking the owner again, when the run was started with the standing acceptance: one Lean file per proof, on a branch named after the unit, pushed to the owner's fork; a pull request to `open-goat/pequalnp-proofs` whose title is the unit's ID and whose body is `Lease: <lease ID>`; and the commit, which shows the clone's `user.name` and `user.email` and the GitHub account's handle and picture. The desk learns the account's handle with every unit taken (the script asks `gh` for it), the reason of every unit handed back, and `model=unknown` (the script sends `PNP_MODEL`, which the pack does not pass).

## The precondition

`desk.py precondition --workspace W` runs when a run starts and changes nothing. It answers `{"ok", "problems", "notes", "login", "gh_config_dir", "origin", "email", "script_sha256", "commit", "missing_tools", "mathlib_build", "workspace"}` and exits 1 when `problems` is not empty, which refuses the start:

- each missing tool, with how to get it;
- `gh` not signed in (`gh api user --jq .login`), with the configuration directory it used;
- a workspace that is not the top of a git clone;
- `origin` (as the clone's configuration writes it) not a GitHub repository, the upstream repository itself, or a repository of an account other than the one `gh` acts as;
- a `user.email` that is not a no-reply address, unless `arf.pequalnp.publicEmail` is true in the clone's own configuration (the address itself is not repeated in the answer);
- no `tools/pnp.sh`.

`mathlib_build` says whether `lean/.lake/packages/mathlib/.lake/build` exists, and `notes` which credentials `git push` uses: `GH_CONFIG_DIR` reaches git only through gh's credential helper, so for an https `origin` whose helper for github.com is not `gh auth git-credential`, and for an SSH `origin`, a note says that git may push as another account than the one gh acts as (the owner can set `credential.https://github.com.helper` to `!gh auth git-credential` in the clone). Neither refuses the start.

## The source

The tiers are the desk's levels, `warmup`, `solid`, `hard` and `open`; each takes its units from the desk at its level (`level` is the tier's own parameter). The pack takes units of kind `prove` only.

**next** (`desk.py next --workspace W --level L`):

1. Each untracked file that is the file of a unit the script has a state file for (`.pnp/<unit>.json`) is moved, unchanged, to `.pnp/set-aside/<unit>-<time>.lean`. Such a file is left by a unit the run no longer works (handed back, withdrawn, lapsed).
2. The workspace must then not differ from its commit, `.pnp/` aside; otherwise nothing is taken and the answer names the paths.
3. `main` is checked out and brought up to date: `git fetch https://github.com/open-goat/pequalnp-proofs.git main` and a fast-forward. Never a reset or a clean; a `main` that cannot be fast-forwarded is a problem the answer names.
4. The script's SHA-256 and the commit are read: the unit's `revision`, `{"script_sha256", "commit"}`. A changed script does not stop the run; each unit records the script it was taken with.
5. `tools/pnp.sh next --level L --kind prove`, and the unit is read from `.pnp/.last.json` and `.pnp/<unit>.json`.

The unit's parameters: `unit_id`, `file`, `module`, `imports` (the desk's imports, joined by commas), `statement_sha256` (see The statement's hash), `level`, `kind` (`prove`), `points` (the lease's price, or empty) and `commit`. Its text, for the agents and quoted as data: `title`, `statement`, `why` (the desk's `unlocks`), `context`, `sketch` and `failed` (the desk's `dead`). Its lease: `{"id", "expires_at"}`.

Other outcomes:

- No unit right now: `{"unit": null, "retry_after_s": N}`, N from the desk's `retry_after_s`.
- The script's guard refuses the statement (exit 2): the unit is handed back with reason `other`, and the answer is a problem naming the guard's reason and the release. A unit of another kind, or one whose answer lacks the file, module, imports, statement or lease the pack reads, is handed back the same way.
- A stop notice on the proofs repository (exit 120): a problem that starts with `STOPPED` and quotes the notice. Nothing is taken; no unit should be taken until the owner has read it.
- Any other failure of the script: a problem quoting its output.

A problem is `{"problem": text}` with exit 1, which the service reports as a failed `next` with nothing taken.

The desk does not offer again for an hour a unit handed back as `other` or `out_of_time` (join.txt). Whether it offers again one handed back for another reason is not known; if it does, the service refuses to record a unit ID twice in a run and hands it back as `other`.

**beat** (`desk.py beat --workspace W --unit U`) runs `tools/pnp.sh beat U` and answers:

| The script | The answer |
| --- | --- |
| exit 0, `lease until T` | `held`, `expires_at` T |
| exit 120, `STOPPED by a notice ...` | `stop`, the notice |
| exit 3, `STOP: ...`, and the desk's page `/desk/step?gap=U` gives a `state` other than `open` or `leased` | `withdrawn`: the desk settled the unit |
| exit 3, and otherwise | `not_renewed`; the lease's `expires_at` from `/desk/lease?id=<lease ID>` when it is live, or that it has ended |
| any other exit, or a page that cannot be read | `not_renewed`, with the reason |

The two pages are read with plain GET requests to `https://pequalnp.com/desk`, `User-Agent: arf-pequalnp`, 15 seconds each, three seconds apart, carrying nothing but the unit's ID and the lease's ID. The lease's ID is read from `.pnp/U.json` and must match `[A-Za-z0-9-]{1,64}`.

**release** (`desk.py release --workspace W --unit U --reason R`) runs `tools/pnp.sh release U R` with one of `hypothesis_too_weak`, `missing_lemma`, `statement_seems_false`, `does_not_elaborate`, `out_of_time`, `other`, and answers `{"released", "detail"}`: released unless the desk's answer is not JSON or holds an `error`. The unit's untracked file is then set aside as above.

## The candidate

The unit's whole file, as the script's `tidy` leaves it (no comments): the imports (`Mathlib`, and modules the unit lists), helpers in the unit's own namespace, and last `theorem <module> : (<statement>) := <proof>`. The script's format rules (join.txt, THE RULES THE CHECKER ENFORCES) apply. A worker writes it in the unit's file in the workspace, runs `tools/pnp.sh tidy <unit>` and `tools/pnp.sh check <unit>` there, and submits the file.

## The statement's hash

`statement_sha256` is the SHA-256, in lowercase hexadecimal, of the statement's UTF-8 bytes after normalising: every run of spaces, tabs, carriage returns and line feeds becomes one space, and there is none at either end. `next` computes it from the desk's answer; the checker never reads the statement from the workspace. Two statements with the same hash differ at most in how much white space separates their tokens; a statement that splits a token, or joins two, hashes otherwise.

## The checker

`checker --workspace W --unit U --file F --module M --imports I --statement-sha256 H --commit C --candidate P` prints one JSON object, `{"verdict", "proved", "unit", "reason", ...}`, and exits:

| Exit | Verdict | When |
| --- | --- | --- |
| 0 | accepted, `proved: 1` | every step below passes; `axioms` lists the axioms the proof uses |
| 1 | unmet | the script's tidy changes the candidate or refuses it; the script's check refuses the file under the format rules or its build fails (`output` holds the script's output); the check does not finish within the project's limit |
| 3 | malformed | the file does not hold exactly one `theorem M : (` at the start of a line, or the text in its parentheses does not hash to H; the proof depends on an axiom other than `propext`, `Classical.choice` and `Quot.sound` (`axioms` lists them) |
| 5 | error | not a verdict on the proof: the workspace is not the clone at C, or differs from it outside F and `.pnp/`; `.pnp/U.json` does not describe the unit (ID, file, module, imports, statement hash); the script says the unit is no longer open; the axioms cannot be listed; a program cannot be started |

The steps, in order:

1. The workspace: `HEAD` is C; `git status` shows no path but F and paths under `.pnp/`; `.pnp/U.json` agrees with the record.
2. The candidate is written to F and `tools/pnp.sh tidy U` runs; a candidate it changes is unmet, so that the candidate in the record is, byte for byte, the file sent. F is left holding the candidate.
3. The exact statement: the text between `theorem M : (` and the matching `) :=`, normalised, hashes to H.
4. `tools/pnp.sh check U`: the script's format rules, then `lake build M` in `lean/`. The time limit is the project's: twenty minutes, plus four for each module the file imports other than Mathlib's, forty-five at most. The whole process group is stopped at the limit.
5. A file `import M` and `#print axioms M`, written in the checker's own temporary directory, is run with `lake env lean` in `lean/`, within ten minutes.

The check runs on the owner's machine with the owner's Lean and Mathlib build; the independent check is the project's own checker on the pull request.

## Publishing

After the service accepts a result (under the owner's standing acceptance, or by the owner's decision), `desk.py publish --workspace W --unit U --candidate P` runs, once, and answers `{"reference", "detail", "settled"?}`:

1. It asks GitHub (`gh pr list --repo open-goat/pequalnp-proofs --head U --state all`) for a pull request whose head is branch U of the account's fork. If there is one, its address is the reference, and nothing is sent again.
2. Otherwise, from `main` (or from branch U, when an earlier try left it), it writes the candidate to the unit's file, runs `tools/pnp.sh check U` (the script's `submit` sends only the bytes its `check` stamped), then `tools/pnp.sh submit U`: one commit of the one file on branch U, pushed to `origin`, the pull request, and the release with reason `submitted`.
3. Whatever happened, the workspace goes back to `main`, and the unit's untracked file, if any, is set aside. Nothing is force-pushed and no branch is deleted, on the fork or in the clone.
4. It asks GitHub again. A pull request found is the reference, whatever the script's exit (the script can fail after the pull request exists, for example at the release); if GitHub cannot be asked, the address `gh pr create` printed is used.
5. Without one: the script's "just proved by someone else" (the unit's file is on `main` already) and a unit the desk says is no longer open or withdrawn answer `settled` with the reason, exit 0, and the unit is recorded as withdrawn; any other failure answers `reference: null` with the script's output, exit 1, and the coordinator may run the step again (`publish_again`).

## The environment

The service gives each command `PATH`, `TMPDIR` and only the names the pack lists: `HOME` for the source's commands and the precondition (git, gh, the script), for the checker (Lake and elan) and for publishing, and `SSH_AUTH_SOCK` for publishing (a push to an SSH address of `origin`). The driver adds `GH_CONFIG_DIR` (see Setup), `GH_PROMPT_DISABLED=1` and `GIT_TERMINAL_PROMPT=0`. Every program runs as an argv list without a shell, with a time limit.

## The reference script, as read on 2026-12-04

What the pack depends on in `tools/pnp.sh` (the version with `PNP_TOOL_VERSION=1`):

- It finds the clone with `git rev-parse --show-toplevel` and keeps its state under `.pnp/`: `.last.json` (the desk's last answer to `next`), `<unit>.json` (the desk's answer for the unit: `gap.{id, file, module, imports, statement, title, unlocks, context, sketch, dead, ...}`, `lease.{id, expires_at, terms.{level, kind, points}}`) and `<unit>.checked` (the SHA-256 and path of the bytes that built).
- `next [--level W] [--kind W]` first reads the stop notice (a file `STOP` on the proofs repository's `main`, fetched from GitHub within 15 seconds; exit 120). It exits 0 with a unit, or with no unit (`no unit right now; ask again in about N seconds` when the desk gives `retry_after_s`, the desk's note otherwise); 1 when the desk refuses or its answer has an unexpected shape; 2 when its statement guard refuses the statement, after writing `.pnp/<unit>.json` and before writing the skeleton. It writes the skeleton `import Mathlib`, the imports, and `theorem <module> : (<statement>) := by sorry` unless the file exists.
- `beat <unit>` reads the stop notice (exit 120), then exits 0 printing `lease until <time>`, or 3 printing `STOP: <the desk's error>` for any answer without a lease. An answer that is not JSON, or no state file for the unit, exits 1.
- `tidy <unit>` removes `--` comments and `/- -/` blocks; only when it removed something does it also strip line ends, keep at most one empty line in a row and end the file with a line break.
- `check <unit>` asks the desk whether the unit is still open (exit 3 when it is not; an unreachable desk is not a refusal), tidies, refuses files outside 1 to 524288 bytes and the format rules (exit 1), runs `lake build <module>` in `lean/` (exit 1 on failure), and writes the stamp.
- `submit <unit>` reads the stop notice (120); takes the lease again when its own record of it has expired (exit 4 when another agent holds the unit); asks the desk whether the unit is open (3); needs the stamp to match the file (1); refuses other changes in `git status --porcelain` but the file and untracked `.pnp/` (1); checks out a new branch named after the unit from the current HEAD, or the existing branch of that name; commits the file; exits 1 with "This unit was just proved by someone else" when the file is on the proofs repository's `main`, after the commit and before any push; pushes with `git push -u origin <unit>`; asks again whether the unit is open (3) and renews the lease (3 when the desk answers that the unit was withdrawn); runs `gh pr create --repo open-goat/pequalnp-proofs --title <unit> --body "Lease: <id>"`; releases with reason `submitted`, and exits non-zero when that release fails, after the pull request exists. HEAD stays on the unit's branch.
- `release <unit> <reason>` prints the desk's answer as it comes and exits 0 even on an HTTP error; it exits 1 when the clone has no state file for the unit, and with curl's code when the desk cannot be reached.

## What the pack does not check

- That the theorem's elaborated statement is the unit's. The comparison is textual: an `open` line, or a helper or instance declared earlier in the file, can change what the same text means. The project's checker and its reviewers are the guard against this.
- Memory: the project's limit of about 6.5 GB is not enforced on the owner's machine.
- Anything git does not show: files git ignores (Lake's build outputs among them) and the clone's `.git/` (configuration, hooks) are not compared with the commit.
- The script itself: whatever version the proofs repository carries is run; its hash is recorded with each unit.
- The project's verdict on a pull request (ACCEPTED, REJECTED, FAULT) is not read back; the record holds the pull request's address.

## The fixtures

A pack cannot carry a git repository, Lean or the site, so each case under `fixtures/` holds a miniature workspace, `ws/`, and the repository's state as `git.json` (its commit and the bytes of its committed files); `fixtures/standin/` holds stand-ins for git (`git`, answering from `git.json`), Lake (`lake`, which builds unless the module names `standin_build_error`, and lists as axioms the names it finds in the module's source) and the script (`pnp.py`, behind each case's `ws/tools/pnp.sh`: `tidy` and `check`, writing no stamp). The case passes `--tools {dir}/../standin` to put them first on `PATH`. The candidate of each case is the unit's file in its workspace, so a check writes no file of the fixture.

| Case | Expected |
| --- | --- |
| P01 | a tidy proof of the exact statement: accepted |
| P02 | a proof using `Classical.choice`: accepted |
| P03 | the statement laid out over several lines: accepted |
| P04 | a comment, which tidy would remove: unmet |
| P05 | a failed build: unmet |
| P06 | another statement: malformed |
| P07 | an axiom of its own: malformed |
| P08 | another file changed in the workspace: error |
| P09 | HEAD not the unit's commit: error |
| P10 | a state file naming another module: error |
