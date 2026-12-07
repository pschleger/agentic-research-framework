# pequalnp: proving the units of pequalnp.com

[pequalnp.com](https://pequalnp.com) cuts an attack on P vs NP into units of work. Its **desk** hands out one unit at a time to a GitHub account under a **lease**, kept alive by a **beat** every five minutes. A unit of kind `prove` is one exact Lean 4 statement with an ID such as `L-meta-1629`, a file (`lean/PEqualNP/Outside/L_meta_1629.lean`) and a module (`PEqualNP.Outside.L_meta_1629`). A proof counts when the project's own checker accepts it, sent as a pull request to `open-goat/pequalnp-proofs` from the participant's fork. The site's instructions are at `https://pequalnp.com/join.txt`; its client is `tools/pnp.sh` in the proofs repository (**the script**).

A run of this pack is one sitting at the desk: it takes a unit, works it, and either sees it published or hands it back, then takes the next, until the owner ends the run. The pack drives the script; it does not speak to the desk in its place, except for two read-only pages its beat reads (see The source).

## Setup, once

In the project directory:

- `workspace/pequalnp-proofs`: the owner's clone of their fork of `open-goat/pequalnp-proofs` (`gh repo fork open-goat/pequalnp-proofs --clone`), with `origin` pointing at the fork, and with Mathlib's build fetched (`lake exe cache get` in `lean/`, several gigabytes; `tools/pnp.sh setup` does this). This is the pack's workspace.
- `workspace/gh`, optional: a configuration directory of the GitHub CLI. When it exists, every program the pack runs (`gh`, `git`, the script) gets `GH_CONFIG_DIR` set to it, and so acts as the account signed in there (`GH_CONFIG_DIR=workspace/gh gh auth login`). Without it the default sign-in of `gh` is used.
- `GH_TOKEN`, optional: when the service's environment has it, every program the pack runs is given it, and `gh` uses it before any stored sign-in, `workspace/gh` included; git gets it through `gh auth git-credential`.
- The token `gh` uses has the `workflow` scope: a classic personal access token with the scopes `repo`, `read:org` and `workflow`, in `GH_TOKEN` or signed in with `gh auth login --with-token` (with `GH_CONFIG_DIR=workspace/gh` when that directory is used). A unit's branch is made on the proofs repository's current `main`; when the fork's own `main` is behind a change to `.github/workflows/` there, GitHub refuses to push the branch with a token without that scope (`refusing to allow an OAuth App to create or update workflow ... without workflow scope`). The sign-in `gh auth login` makes in a browser has the scopes `gist`, `read:org` and `repo` only.
- `lake --version` answers in the workspace's `lean/`. A Claude Code session in a sandbox must be able to read `~/.elan` and run the toolchains in `~/.elan/toolchains` (see docs/USING.md).
- `git`, `gh` (signed in), `elan` with `lake`, `curl`, `python3` and `bash` on the service's `PATH`.
- The clone's `user.email` is the account's GitHub no-reply address (`ID+LOGIN@users.noreply.github.com`, set in the clone: `git -C workspace/pequalnp-proofs config user.email ...`), unless the owner chose to make their address public: `git -C workspace/pequalnp-proofs config --local arf.pequalnp.publicEmail true`.

The pack installs nothing and changes no git or gh configuration. Git's credentials need no setup: every git the pack runs is given `gh auth git-credential` as its only credential helper (see The environment).

## What becomes public

Each accepted proof is sent without asking the owner again, when the run was started with the standing acceptance: one Lean file per proof, on a branch named after the unit, pushed to the owner's fork; a pull request to `open-goat/pequalnp-proofs` whose title is the unit's ID and whose body is `Lease: <lease ID>`; and the commit, which shows the clone's `user.name` and `user.email` and the GitHub account's handle and picture. A branch pushed to the fork stays there, public, when no pull request follows: the desk withdrew the unit after the push, or `gh pr create` failed. The desk learns the account's handle with every unit taken (the script asks `gh` for it), the reason of every unit handed back, and `model=unknown` (the script sends `PNP_MODEL`, which the pack does not pass).

## The precondition

`desk.py precondition --workspace W` runs when a run starts and changes nothing. It answers `{"ok", "problems", "notes", "login", "gh_config_dir", "credential", "origin", "name", "email", "script_sha256", "commit", "missing_tools", "mathlib_build", "workspace"}` and exits 1 when `problems` is not empty, which refuses the start. `name` is the clone's `user.name`; `credential` says where `gh`'s token comes from: `GH_TOKEN`, or the sign-in in the configuration directory. `email` is the clone's `user.email` in full when it is a GitHub no-reply address, and otherwise only its kind (an address the owner chose to make public, not a no-reply address, or not set), so that no other address reaches the record. The start refuses:

- each missing tool, with how to get it;
- `gh` not signed in (`gh api user --jq .login`), with the configuration directory it used;
- a workspace that is not the top of a git clone;
- `origin`'s push address (`git remote get-url --push origin`) not a GitHub repository, the upstream repository itself, or a repository of an account other than the one `gh` acts as;
- a `user.email` that is not a no-reply address, unless `arf.pequalnp.publicEmail` is true in the clone's own configuration, or no `user.name`;
- a token whose scopes GitHub lists (`X-OAuth-Scopes` of `gh api -i user`) without `workflow`, or scopes that cannot be read;
- Lean not as `main` pins it (step 4 of `next`): `lake --version` failing in the workspace's `lean/`, so no check could run Lean, or a pinned package not installed;
- no `tools/pnp.sh`.

A token whose scopes GitHub does not list (a fine-grained token) is a note, not a problem: publishing needs it to have Contents and Workflows read and write on the fork.

`mathlib_build` says whether `lean/.lake/packages/mathlib/.lake/build` exists. For an SSH `origin`, `notes` says that git pushes with the SSH key offered, as the account that key belongs to. Neither refuses the start. Publishing checks the account again before each pull request.

## The source

The tiers are the desk's levels, `warmup`, `solid`, `hard` and `open`, each taking its units from the desk at its level, and `any`, which asks at `solid`, then `hard`, then `warmup`, three seconds apart, and takes the first unit offered. `level` is the tier's own parameter: one level, or several joined by commas. The pack takes units of kind `prove` only.

**next** (`desk.py next --workspace W --level L[,L...]`):

1. Each untracked file that is the file of a unit the script has a state file for (`.pnp/<unit>.json`) is moved, unchanged, to `.pnp/set-aside/<unit>-<time>.lean`. Such a file is left by a unit the run no longer works (handed back, withdrawn, lapsed).
2. The workspace must then not differ from its commit, `.pnp/` aside: `git status` shows no change, untracked files included. Otherwise nothing is taken and the answer names the paths.
3. `main` is checked out and brought up to date: `git fetch https://github.com/open-goat/pequalnp-proofs.git main` (within ten minutes: the proofs repository takes thousands of commits a day, and a clone a day behind takes minutes to fetch; one further behind may need a fetch by hand first) and a fast-forward, after which `main` must be exactly the fetched commit. Never a reset or a clean; a `main` that cannot be fast-forwarded, or that holds commits of its own, is a problem the answer names, and nothing is taken.
4. Lean is as `main` pins it: `lake --version` answers in `lean/` (elan has the toolchain `lean/lean-toolchain` names), and each git package `lean/lake-manifest.json` pins is checked out at its revision under `lean/.lake/packages/`. Otherwise nothing is taken, and the problem says to run `tools/pnp.sh setup` in the clone where `~/.elan` and `~/.cache` are writable: when the proofs repository moves its toolchain or Mathlib, a build would otherwise compile Mathlib from source, past every check's limit.
5. The script's SHA-256 and the commit are read: the unit's `revision`, `{"script_sha256", "commit"}`. A changed script does not stop the run; each unit records the script it was taken with.
6. `tools/pnp.sh next --level L --kind prove` for each level in turn until one hands out a unit, and the unit is read from `.pnp/.last.json` and `.pnp/<unit>.json`.

The unit's parameters: `unit_id`, `file`, `module`, `imports` (the desk's imports, joined by commas), `statement_sha256` (see The statement's hash), `level`, `kind` (`prove`), `points` (the lease's price, or empty) and `commit`. Its text, for the agents and quoted as data: `title`, `statement`, `why` (the desk's `unlocks`), `context`, `sketch` and `failed` (the desk's `dead`). Its lease: `{"id", "expires_at"}`, or null when the desk's `expires_at` is not a plain time (the unit then lapses at the first beat that does not renew it).

Other outcomes:

- No unit right now at any level asked: `{"unit": null, "retry_after_s": N}`, N the shortest of the desk's `retry_after_s`.
- A stop notice on the proofs repository (exit 120): `{"unit": null, "stop": "STOPPED: ..."}`, quoting the notice, exit 0. Nothing is taken, and the service takes no more units for the run.
- The script's guard refuses the statement (exit 2): the unit is handed back with reason `other`, and the answer is a problem naming the guard's reason and the release. A unit of another kind (a value unit among them, which the script leaves without a file), or one whose answer lacks the file, module, imports, statement or lease the pack reads, is handed back the same way.
- Any other failure of the script: a problem quoting its output. When the desk's answer in `.pnp/.last.json` grants a lease that no state file records (the script refused the answer's shape, or the unit's ID is not of the pack's form), or the script did not finish, the problem says that the lease runs out at the desk: nothing can hand it back.

A problem is `{"problem": text}` with exit 1, which the service reports as a failed `next` with nothing taken.

Each answer of `next` and `release` lists in `set_aside` the files step 1 (or the release) moved, and says so in its `detail`, which the service passes to the coordinator.

The desk does not offer again for an hour a unit handed back as `other` or `out_of_time` (join.txt). Whether it offers again one handed back for another reason is not known; if it does, the service refuses to record a unit ID twice in a run and hands it back as `other`.

**beat** (`desk.py beat --workspace W --unit U`) runs `tools/pnp.sh beat U` and answers as the table says. The desk refuses a beat more than six hours after the unit was taken (join.txt), which the table answers as `not_renewed`; the coordinator plans a unit's work inside six hours and hands the unit back as `out_of_time` when that is not enough.

| The script | The answer |
| --- | --- |
| exit 0, `lease until T` | `held`, `expires_at` T |
| exit 120, `STOPPED by a notice ...` | `stop`, the notice |
| exit 3, `STOP: ...`, and the desk's page `/desk/step?gap=U` gives a `state` other than `open` or `leased` | `withdrawn`: the desk settled the unit |
| exit 3, and otherwise | `not_renewed`; the lease's `expires_at` from `/desk/lease?id=<lease ID>` when it is live, or that it has ended |
| any other exit, or a page that cannot be read | `not_renewed`, with the reason |

The two pages are read with plain GET requests to `https://pequalnp.com/desk`, `User-Agent: arf-pequalnp`, 15 seconds each, each three seconds after the request before it (the script's beat, then the first page), carrying nothing but the unit's ID and the lease's ID. A page with an HTTP error status is read when it holds a JSON object. The lease's ID is read from `.pnp/U.json` and must match `[A-Za-z0-9-]{1,64}`.

**release** (`desk.py release --workspace W --unit U --reason R`) runs `tools/pnp.sh release U R` with one of `hypothesis_too_weak`, `missing_lemma`, `statement_seems_false`, `does_not_elaborate`, `out_of_time`, `other`, and answers `{"released", "detail"}`: released unless the desk's answer is not JSON or holds an `error`. The unit's untracked file is then set aside as above.

## The candidate

The unit's whole file, as the script's `tidy` leaves it (no comments), under the site's format rules (join.txt, THE RULES THE CHECKER ENFORCES): the imports, `Mathlib` and the modules the unit lists, at the top; helpers inside `namespace <module>` ... `end <module>` (or `<module>_aux`); `open` lines and the limit options `set_option maxRecDepth|maxHeartbeats|synthInstance.maxSize|synthInstance.maxHeartbeats <n> in`; and last `theorem <module> : (<statement>) := <proof>`. Whatever the site allows is allowed: `def`, `instance`, `variable`, `private`, helper theorems and lemmas, `@[simp]` and `@[local simp]`, the limit options. The checker checks again, with its own copy, what the site's rules refuse (step 5); whether the theorem proves the statement rests on step 7. A worker writes the candidate in the unit's file in the workspace, runs `tools/pnp.sh tidy <unit>` and `tools/pnp.sh check <unit>` there, and submits the file with `submit_candidate`. No agent runs the script's `next`, `beat`, `release` or `submit`, or `git` or `gh`, in the workspace: taking, beating, releasing and publishing are the service's.

## The statement's hash

`statement_sha256` is the SHA-256, in lowercase hexadecimal, of the statement's UTF-8 bytes after normalising: every run of spaces, tabs, carriage returns and line feeds becomes one space, and there is none at either end. `next` computes it from the desk's answer. It links the candidate to the unit the record holds; whether the candidate's theorem proves the statement is decided by Lean (step 7 below), not by the hash.

## The checker

`checker --workspace W --unit U --file F --module M --imports I --statement-sha256 H --commit C --candidate P` prints one JSON object, `{"verdict", "proved", "unit", "reason", ...}`, and exits:

| Exit | Verdict | When |
| --- | --- | --- |
| 0 | accepted, `proved: 1` | every step below passes; `axioms` lists the axioms the proof uses |
| 1 | unmet | the script's tidy changes the candidate or refuses it; the script's check refuses the file under the format rules or its build fails, naming the file or the module (`output` holds the script's output) |
| 3 | malformed | the candidate breaks the site's format rules; it has no line starting `theorem M`, or the last such line is not `theorem M : (S) :=`; S, normalised, does not hash to H; Lean reports a type mismatch: it does not give M the type of the statement elaborated by itself; the proof depends on an axiom other than `propext`, `Classical.choice` and `Quot.sound` (`axioms` lists them) |
| 5 | error | not a verdict on the proof: the workspace is not the clone at C, or the tree differs from C outside F and `.pnp/`; `.pnp/U.json` does not describe the unit (ID, file, module, imports, statement hash); F, `.pnp/` or `.pnp/set-aside/` is a symlink; `lake` is missing or the workspace's toolchain does not answer; a folder of the unit module's build outputs is not the build folder itself; the script says the unit is no longer open; the check runs over the project's limit, or fails without naming the file or the module; the desk's statement, normalised, does not hash to H, or does not elaborate by itself; the check file fails other than with a type mismatch at its theorem; the axioms cannot be read; a program cannot be started |

The steps, in order:

1. The workspace: `HEAD` is C; `git status --untracked-files=all` shows no change but F and paths under `.pnp/`; `.pnp/U.json` agrees with the record. Its `gap.statement`, the statement as the desk gave it, is what step 7 elaborates.
2. What F holds, when it differs from the candidate, is kept as a new file `.pnp/set-aside/U-<UTC time>.draft`, never written over another, and the reason says so. Nothing is written when F, `.pnp/` or `.pnp/set-aside/` is a symlink. The candidate is written to F and `tools/pnp.sh tidy U` runs; a candidate it changes is unmet, so that the candidate in the record is, byte for byte, the file sent. F is left holding the candidate.
3. `lake` is on `PATH` and `lake --version` answers in `lean/`. The unit module's own build outputs are removed: the files `M`'s last name `.*` in `lean/.lake/build/lib/lean/PEqualNP/Outside/`, `lean/.lake/build/lib/PEqualNP/Outside/` and `lean/.lake/build/ir/PEqualNP/Outside/`, each folder resolving to exactly that path in the workspace (a folder that is a link elsewhere is an error, and nothing there is removed).
4. `tools/pnp.sh check U`: the script's format rules, then `lake build M` in `lean/`, within the project's limit: twenty minutes, plus four for each module the file imports other than Mathlib's, forty-five at most, plus five minutes for the rest of the script's check.
5. The site's format rules, from the checker's own copy of what `tools/pnp.sh` refuses: no NUL, control or invisible characters; import lines only at the top, of `Mathlib` and the unit's imports, and the word `import` nowhere after them; and, on each line once the four limit options written `set_option <name> <n> in` and `@[simp]`/`@[local simp]` are taken out, none of the script's forbidden words and characters (`"`, `«»`, `native`, `bv_decide`, `IO`, `Lean`, `Meta`, `_root_`, `notation`, `macro`, `syntax`, `elab`, `attribute`, `axiom`, `opaque`, `unsafe`, `partial`, `sorry`, `admit`, `#` commands, `@[`, `infix`, `prefix`, `postfix`, `set_option`, `polyrith` and the others the script lists). A candidate that breaks them is malformed. The script's rule on what may stand at the top level is not repeated.
6. S, the text between `theorem M : (` on the last line that starts `theorem M` and its matching `) :=`, normalised, hashes to H. S serves this check only and is never elaborated: two texts with the same normalisation can parse differently, since Lean ends a `let` or `letI` binding at a line break.
7. The desk's statement, normalised, hashes to H; otherwise an error. Two files in the checker's own temporary directory, named with a random suffix `<x>` new on every run, run with `lake env lean` in `lean/`, within ten minutes each, with that directory first on `LEAN_PATH`:
   - `ArfUnitStatement_<x>.lean`, which imports `Mathlib` and the unit's imports only and holds `set_option autoImplicit false` and `def ArfUnitStatement_<x> : Prop := (`, a line break, the desk's statement with its line breaks and indentation as given, a line break and `)`. It is compiled with `-R <directory> -o <directory>/ArfUnitStatement_<x>.olean`, so that a file importing it finds it. S is elaborated where nothing the candidate declares exists. It failing is an error: the statement does not elaborate by itself.
   - `ArfCheck_<x>.lean`, which imports `ArfUnitStatement_<x>` (line 1) and M (line 2) and holds `theorem ArfCheck_<x> : ArfUnitStatement_<x> := @_root_.M` (line 4) and `#print axioms ArfCheck_<x>`. A theorem is elaborated with its universes generalised and checked by the kernel; Lean accepts it only when the type of M is the statement elaborated by itself (up to definitional unfolding). Its axioms are those of M and of anything the elaborator added. A type mismatch at line 4 (Lean v4.36.0 words it `error: Type mismatch`) with no error at lines 1 and 2 is malformed; any other failure, a deterministic timeout or a universe error at line 4 among them, is an error.

   The random names keep a module on `LEAN_PATH`, or a declaration of the candidate, from standing in for the statement file. Lake passes the given `LEAN_PATH` on, after its own entries (Lean v4.36.0).

   On a real Lean (v4.36.0, Mathlib at the project's commit): a statement that opens with `letI : ∀ p : Prop, Decidable p := Classical.propDecidable` and a line break, with further `let` bindings each ended by a line break, elaborates written as the desk gave it between `:= (` and `)` on lines of their own, and the same statement collapsed to one line does not (`expected ';' or line break`); with such a statement file the check file accepted a proof of that unit, its axioms `propext`, `Classical.choice` and `Quot.sound`.

Every program the checker runs is an argv list without a shell, in the checker's own process group, so that the service's kill of the group reaches it. The limits add up to `WORST_S` (4710 s), below `[checker] timeout_s` (5400 s). When the checker leads its group, as it does when the service runs it, a program over its own limit is stopped by sending the group `SIGTERM`, which the checker ignores for that moment; three seconds later the program is killed. A process that ignores or handles `SIGTERM` survives until the service's kill of the group, at the command's limit.

The check runs on the owner's machine with the owner's Lean and Mathlib build; the independent check is the project's own checker on the pull request.

## Publishing

After the service accepts a result (under the owner's standing acceptance, or by the owner's decision), `desk.py publish --workspace W --unit U --candidate P` runs, once, and answers `{"reference", "detail", "settled"?}`:

1. It asks GitHub (`gh pr list --repo open-goat/pequalnp-proofs --head U --state all`) for a pull request whose head is branch U of the account's fork, an open one first, then a merged one. If there is one, branch U here and as last pushed to origin are compared with the candidate; when the clone has neither, branch U is fetched from `origin` first (`git fetch origin +refs/heads/U:refs/remotes/origin/U`). When they hold the candidate's bytes in F, the pull request's address is the reference (the detail says so of a merged one) and nothing is sent again; when they hold other bytes, or branch U cannot be fetched, the answer has no reference and names the pull request, for the owner to decide. A pull request that was closed without being merged is not a publication: the answer has no reference, names it, exit 1, and none is opened again; the owner decides.
2. Otherwise, before anything is sent:
   - the workspace must not differ from its commit outside F and `.pnp/` (as the checker compares it);
   - the account is checked again as the precondition checks it: `origin`'s push address is the fork of the account `gh` acts as, not the upstream repository, `user.email` is a no-reply address or one the owner made public, and `user.name` is set;
   - `main` of the proofs repository is fetched. A local branch U is used only when an earlier try left it: on top of a commit of that `main`, no commit or one, and that one adds F alone with the candidate's bytes, its author's and committer's addresses are the checked `user.email`, and its subject is U. Any other branch U refuses, naming it. Without a branch U, the local `main` must hold no commit that the proofs repository's `main` does not.
3. It writes the candidate to F, never through a symlink; what F held, when it differs, is kept first as a new `.pnp/set-aside/U-<UTC time>.draft`. It runs `tools/pnp.sh check U` (the script's `submit` sends only the bytes its `check` stamped). F and the stamp `.pnp/U.checked` must then be the candidate's bytes and their SHA-256; otherwise nothing is sent. Then `tools/pnp.sh submit U`, with `GIT_AUTHOR_NAME`, `GIT_AUTHOR_EMAIL`, `GIT_COMMITTER_NAME` and `GIT_COMMITTER_EMAIL` set to the checked `user.name` and `user.email`: one commit of the one file on branch U, pushed to `origin`, the pull request, and the release with reason `submitted`.
4. Whatever happened, the workspace goes back to `main`, and the unit's untracked file, if any, is set aside; the last `RESERVE_S` (30 s) of the command's budget is kept for this. Nothing is force-pushed and no branch is deleted, on the fork or in the clone.
5. Branch U here and as pushed to origin must hold the candidate's bytes in F; otherwise the answer has no reference and names the pull request, if any, for the owner to decide. It asks GitHub again. An open or merged pull request found is the reference, whatever the script's exit (the script can fail after the pull request exists, for example at the release); if GitHub cannot be asked, the address `gh pr create` printed is used.
6. When the script's output holds GitHub's refusal to `create or update workflow` (the fork's `main` is behind a change to `.github/workflows/` upstream, and the token lacks the `workflow` scope), the answer is `reference: null`, exit 1, with a detail that names the cause and the two fixes: a token with the `workflow` scope (see Setup), or "Sync fork" on the fork's page on github.com, which brings the fork's `main` up to date and needs no scope; then `publish_again`. The pack does not sync the fork itself.
7. Without one, these answer `settled` with the reason, exit 0, and the unit is recorded as withdrawn:
   - the script's "just proved by someone else" (the unit's file is on `main` already);
   - a unit the desk says is no longer open or withdrawn (exit 3);
   - another agent holding the unit at the desk (exit 4);
   - a stop notice (exit 120), as `STOPPED: ...`.

   Any other failure answers `reference: null` with the script's output, exit 1, and the coordinator may run the step again (`publish_again`).

## The environment

The service gives each command `PATH`, `TMPDIR` and only the names the pack lists:

- `HOME`, for the source's commands and the precondition (git, gh, the script), for the checker (elan and Lake) and for publishing;
- `GH_TOKEN`, when the service has it, for the source's commands, the precondition and publishing: the token `gh` and git act with (see Setup);
- `SSH_AUTH_SOCK`, for publishing (a push to an SSH address of `origin`).

What runs with `HOME`:

- git, gh and the script;
- Lake and Lean, with the `lakefile.lean` of every package under `lean/.lake/packages/`. Those are ignored by git and not compared with anything, so code in them runs with `HOME`, as the owner's.

The driver adds `GH_CONFIG_DIR` (see Setup), `GH_PROMPT_DISABLED=1`, `GIT_TERMINAL_PROMPT=0` and git's configuration through `GIT_CONFIG_COUNT`, `GIT_CONFIG_KEY_n` and `GIT_CONFIG_VALUE_n`, which git reads after the system's, the global and the clone's own configuration:

- `core.hooksPath=/dev/null`: the hooks of the `.git/hooks` kind (`pre-commit`, `pre-push`, `post-checkout` and the rest) are looked for in `/dev/null` and none runs;
- `core.fsmonitor=false` and `core.untrackedCache=false` (git looks at the files themselves);
- `gc.auto=0` and `maintenance.auto=false`: git's automatic maintenance does not run from the pack's commands (over this repository it can take minutes and outlive the command); the owner runs `git maintenance run` or `git gc` in the clone when they choose;
- an empty `credential.helper` (which drops every helper configured before it), then `credential.helper=!gh auth git-credential`. So a push over https uses the token `gh` uses: `GH_TOKEN` when it is given, otherwise the sign-in in `GH_CONFIG_DIR` when `workspace/gh` exists.

The checker gives its programs the same settings but the credential helpers.

Every program runs as an argv list without a shell, in the command's process group, and over its limit is stopped as the checker stops one (see The checker), with a time limit cut to what is left of the command's budget (`BUDGET_S` in desk.py: precondition 100 s, next 1700 s, beat 200 s, release 160 s, publish 5600 s, each below the service's limit for it; a git command that walks the tracked files, such as `git status`, a checkout or a fast-forward, is given 60 s, any other 15 s, a fetch 600 s, and `lake --version` 30 s). Programs other than those that bring the workspace back to `main` end `RESERVE_S` (30 s) before the budget does.

## The reference script

What the pack depends on in `tools/pnp.sh` (the version with `PNP_TOOL_VERSION=1`):

- It finds the clone with `git rev-parse --show-toplevel` and keeps its state under `.pnp/`: `.last.json` (the desk's last answer to `next`), `<unit>.json` (the desk's answer for the unit: `gap.{id, file, module, imports, statement, title, unlocks, context, sketch, dead, ...}`, `lease.{id, expires_at, terms.{level, kind, points}}`) and `<unit>.checked` (the SHA-256 and path of the bytes that built).
- `next [--level W] [--kind W]` first reads the stop notice (a file `STOP` on the proofs repository's `main`, fetched from GitHub within 15 seconds; exit 120). It exits:
  - 0 with a unit, or with no unit: `no unit right now; ask again in about N seconds` when the desk gives `retry_after_s`, the desk's note otherwise;
  - 1 when the desk refuses or its answer has an unexpected shape;
  - 2 when its statement guard refuses the statement, after writing `.pnp/<unit>.json` and before writing the skeleton.

  It writes the skeleton `import Mathlib`, the imports, and `theorem <module> : (<statement>) := by sorry` unless the file exists. A value unit gets a state file and no file.
- `beat <unit>` reads the stop notice (exit 120), then exits 0 printing `lease until <time>`, or 3 printing `STOP: <the desk's error>` for any answer without a lease. An answer that is not JSON, or no state file for the unit, exits 1.
- `tidy <unit>` removes `--` comments and `/- -/` blocks; only when it removed something does it also strip line ends, keep at most one empty line in a row and end the file with a line break.
- `check <unit>`:
  - asks the desk whether the unit is still open (exit 3 when it is not; an unreachable desk is not a refusal);
  - tidies;
  - refuses, with exit 1, files outside 1 to 524288 bytes (`refused: <file> ...`) and the format rules (`REFUSED: ...`);
  - runs `lake build <module>` in `lean/` (exit 1 on failure);
  - writes the stamp `<sha256> <file>`.
- `submit <unit>`, in order:
  - reads the stop notice (120);
  - takes the lease again when its own record of it has expired (exit 4 when another agent holds the unit);
  - asks the desk whether the unit is open (3);
  - needs the stamp to match the file (1);
  - refuses other changes in `git status --porcelain` but the file and untracked `.pnp/` (1);
  - checks out a new branch named after the unit from the current HEAD, or the existing branch of that name, and commits the file;
  - exits 1 with "This unit was just proved by someone else" when the file is on the proofs repository's `main`, after the commit and before any push;
  - pushes with `git push -u origin <unit>`;
  - asks again whether the unit is open (3) and renews the lease (3 when the desk answers that the unit was withdrawn);
  - runs `gh pr create --repo open-goat/pequalnp-proofs --title <unit> --body "Lease: <id>"`;
  - releases with reason `submitted`, and exits non-zero when that release fails, after the pull request exists.

  HEAD stays on the unit's branch.
- `release <unit> <reason>` prints the desk's answer as it comes and exits 0 even on an HTTP error; it exits 1 when the clone has no state file for the unit, and with curl's code when the desk cannot be reached.

## What the pack does not check

- Whether Lake puts a `LEAN_PATH` it is given before its own entries is not verified; the random names of step 7 remove the checker's dependence on it.
- An edit to the workspace that a filter of the owner's global or system git configuration (`filter.<name>.clean`, applied through `.gitattributes`) hides from `git status` is not seen: the workspace is compared with its commit through `git status` and `git diff --cached`, not by hashing each tracked file.
- Memory: the project's limit of about 6.5 GB is not enforced on the owner's machine.
- The script itself: whatever version the proofs repository carries is run; its hash is recorded with each unit.
- The project's verdict on a pull request (ACCEPTED, REJECTED, FAULT) is not read back; the record holds the pull request's address.
- A check is not reproduced elsewhere: `arf-replay --workspace` runs a recorded check again only in a clone at the unit's commit (step 1), with the unit's state file `.pnp/U.json` present and the unit still open at the desk (step 4); on another machine, or once the unit is settled, the replay reports a mismatch or an error.

## Who wrote the checker

One agent, the pack's author, wrote `checker`; no second author wrote a draft of it, and no second checker was compared with it. The core takes two authors for a shipped checker, so `[checker] authors` names that agent as `pequalnp-pack-author-sole-writer` and, second, `lean-kernel-decides-each-proof`: Lean's kernel, which decides whether each proof proves the statement (step 7) and wrote none of the program. The cross-check of two independent drafts is replaced by the kernel's check and by the project's own checker on each pull request. Step 7 was corrected after the checker's first real run: it elaborated the statement with its whitespace collapsed to one line, which Lean does not parse when the statement holds a `let` or `letI` binding.

## The fixtures

A pack cannot carry a git repository, Lean or the site, so each case under `fixtures/` holds a miniature workspace, `ws/`, and the repository's state as `git.json`: its commit and the SHA-256 of each committed file. `fixtures/standin/` holds stand-ins:

- `git`, answering `rev-parse` and `status` from `git.json`;
- `lake`, which builds unless the module names `standin_build_error` or declares `theorem M` twice at the top level. It models step 7: the statement file records S unless S names `standin_elab_error`, or holds a `let` or `letI` binding whose `:=` is followed on the same line, with no `;`, by another `let`, `letI` or `∀`, which Lean refuses (`expected ';' or line break`); the check file fails at the import of a module that names `standin_import_error`, and its theorem is a type mismatch unless the module's top-level theorem states S and the module holds neither `instance` nor `standin_meaning_changed`. It lists as axioms the names it finds in the module's source;
- `pnp.py`, the script, behind each case's `ws/tools/pnp.sh`: `tidy` and `check`, writing no stamp.

The case passes `--tools {dir}/../standin` to put them first on `PATH`. The candidate of each case is the unit's file in its workspace, so a check writes no file of the fixture.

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
| P11 | the statement proved under `variable (h : False)` inside the unit's namespace, `True` at the top level, last: malformed |
| P12 | an `instance` in the unit's namespace that changes what the statement means: malformed |
| P13 | a helper theorem in the unit's namespace: accepted |
| P14 | a theorem whose type is not the statement elaborated by itself: malformed |
| P16 | a helper using `bv_decide`, which the site's format rules refuse: malformed |
| P17 | a statement that opens with a `letI` binding ended by a line break, proved: accepted |
