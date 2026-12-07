# Using the framework

The framework helps you do research with Claude Code. You open Claude Code in a project that holds a problem pack and start a run. Your session becomes the coordinator: it tries competing lines of inquiry through subagents, talks the work through with you, and records every attempt. A result is verified only when a checker that was frozen before the result existed has passed it, and it stands once you accept it. Every run leaves a record from which its results can be explained and checked again by someone who took no part in it.

Results are reviewed independently afterwards, by people who took no part in the run, so the framework does not try to defend against an agent that sets out to cheat: its rules guard against ordinary mistakes, such as an agent fooling itself, and the record is what a reviewer checks.

## What you need

- Claude Code.
- [uv](https://docs.astral.sh/uv/) and `python3` on your `PATH`.
- Optionally, [cyoda-go](https://github.com/cyoda/cyoda-go) as `cyoda` on your `PATH` (see [Cyoda](#cyoda)).

Nothing else needs installing, running or configuring.

## Install

The framework is a Claude Code plugin, switched on per project. Add its repository as a plugin marketplace once, then install the plugin in each research project, from that project's directory:

```
claude plugin marketplace add <repository>
claude plugin install arf@arf --scope local
```

`<repository>` is the framework's GitHub repository (`owner/name`), a git URL, or the path of a checkout. `--scope local` switches the plugin on in this project for you alone. `--scope project` instead records the setting in the project's `.claude/settings.json`, so that it is shared, through the repository, with everyone who works on the project.

To try the plugin for one session without installing it, start Claude Code in the project's directory and load the plugin from a checkout of the framework:

```
claude --plugin-dir <checkout>
```

A session that runs inside a sandbox, such as Agent Safehouse, needs read access to the plugin's directory: the checkout given to `--plugin-dir`, or Claude Code's plugin cache for an installed plugin. Without it Claude Code does not load the plugin, and `/arf:run` is an unknown command. Read-only access is enough.

In a project where you never use the plugin, it creates nothing.

## A first run on the toy pack

The toy pack's claim is a text file holding one integer, which must be at or above a floor and below a number to beat. It is small enough to see the whole process in a few minutes.

1. Make a project and copy the toy pack into it from a checkout of the framework (`git clone <repository>` makes one):

   ```
   mkdir -p ~/arf-try/packs
   cp -R <checkout>/server/tests/fixtures/toy-pack ~/arf-try/packs/toy-pack
   cd ~/arf-try
   ```

2. Install the plugin there as above, or use `--plugin-dir`, and open Claude Code. The first session needs network access once: uv builds the ledger service's environment, with its Python dependencies, as the session starts. If that fails, the ledger tools are missing and `/mcp` shows the plugin's `ledger` server as failed; connect to the network and reconnect the server from `/mcp`, or start Claude Code again.
3. Start a run on the pack's smoke tier, its smallest instances:

   ```
   /arf:run toy-pack --tier smoke
   ```

4. The coordinator asks how involved you want to be and whether to set a budget, and then asks you to start the run.
5. The toy pack has no frozen checker, so two checker-author agents each write one. The coordinator tells you how each decides, how they did on the pack's test cases, where it probed them for disagreements, and which it recommends. You choose one to freeze.
6. Workers try routes to the target, and the coordinator has each candidate checked. A candidate that passes is verified, and the coordinator asks whether you accept it.
7. When you are done, tell the coordinator to end the run, then run `/arf:report`.

`/arf:status` shows the run at any time.

Ledger calls never ask for permission. The agents' own work, writing files and running scripts in the project, follows the session's permission mode, so in the default mode each such step can stop the run with a prompt. For a run that should go on unattended, start the session with permissions that let the agents write and run in the project: `claude --permission-mode acceptEdits` approves file edits without asking, while commands still ask, and allow rules such as `--allowed-tools "Bash(python3 *)"`, or the same rules under `permissions.allow` in `.claude/settings.local.json`, approve the commands they match. `claude --dangerously-skip-permissions` approves every action anywhere on the machine, and Claude Code recommends it only inside a sandbox with no internet access.

The toy pack also holds a reference `checker.py`, which the framework's own tests use. Agents can read it, so a run on the toy pack shows how the process works, not how independent its checkers are.

## What you will be asked and why

Eight decisions are yours. The coordinator puts each to you in plain language, with what you need to decide and its recommendation, and records your answer exactly as you gave it, with the choices it offered, if any. You can ask for more, or to see anything in full, before you answer.

- **Starting a run:** the pack, tier, mode and budget. The run checks against a copy of the pack as it is at that moment. For a pack that permits it, the same decision can include a standing acceptance: results the check verifies are then accepted, and published, without a question each. It covers accepting and publishing and nothing else; every other decision below stays yours. See "Taking part in pequalnp".
- **Freezing a checker:** which of two independently written checkers judges every result on the target. Once frozen it cannot be changed for that target version, which is what makes its verdicts comparable.
- **Accepting a result:** whether a verified result stands. An accepted result is final: it cannot be revised or refuted after that.
- **Approving a branch target:** whether a related question found during the run may have its results accepted and reported, beside the run's score and never in it.
- **Changing the mode:** how often the coordinator stops for you. It never changes what counts as verified.
- **Ending the run:** the run's score is fixed at its best verified results, and nothing more can be done in the run.
- **Hiding or showing an ended case:** whether the case appears in the case UI's views. See "Looking at cases in the browser".
- **Removing a pack:** whether a finished pack is deleted from the project with everything it holds. See "Removing a pack".

The modes are:

| Mode | The coordinator stops |
| --- | --- |
| Hands-on | Often: it shows what it learned, proposes what to try next, and decides with you |
| Checkpoint | At moments it judges worth a conversation, such as a change of direction or a result ready to accept |
| Autonomous | Only for your decisions |

## Reading the report

`/arf:report` writes `runs/<run id>/REPORT.md` in the project: a compact digest of the run's record, written for agents rather than for reading through. It gives every fact once, with the IDs and hashes that find it in the export: the run's terms, the coordinator's account of what happened and what was learned, your decisions with what you were shown and the choices offered, every attempt with its events in order, what was verified and with which check, any branch targets, the usage by role, and the commands that check every result again. To have any part of it explained, ask the coordinator, which works from the report. It can be written at any time, during the run or long after it.

## Reproducing a result

`/arf:report` also writes the run's export into `runs/<run id>/export/`. `arf-replay` runs every check the export records again, from the export alone, and reports each as reproduced, different, or could not be run, with the verdict then and now. It needs no Claude, no plugin and no Cyoda: only the framework's package and the programs the checkers run. From a checkout:

```
uvx --from <checkout>/server arf-replay runs/<run id>/export
```

`--heldout <directory>` gives it a pack's held-out data, for checks that read it, and `--json` prints the results as JSON. `uvx --from <checkout>/server arf-report <export directory>` prints the report written from an export alone, or writes it to a file with `-o FILE`.

## Sharing an export

The export is what you share with a reviewer or archive: the project's whole event log, each event with the time it was recorded and the hash of the one before, with every candidate, checker, output and pack copy the run's checks used. The log covers every run in the project, because it is one hash chain, so sharing one run's export also shares the other runs' briefs, claims and decisions; to share a run on its own, keep it in a project of its own. A reviewer runs `arf-replay` on it; an export altered after the fact fails replay. Held-out data is not in an export; a reviewer who has it passes it with `--heldout`.

## Where the record lives

Everything a run records is in `.arf/` in the project: the ledger, every artifact by its content hash, and the copy of each pack a run started with. `.arf/` keeps itself out of git, so the export is the thing to share. Moving or archiving the project takes the record along. Workers' and referees' files, exports and reports are under `runs/` in the project, and checker authors work in directories outside it.

Your messages in a session reach the ledger through `.arf/inbox.jsonl` while that session's ledger service runs. They are recorded from the moment the session starts or resumes a run; what you wrote in the session before that is passed over. If the ledger service restarts during a run, the messages you send before the coordinator's next step on the run are recorded with that step. The file is emptied as it is read, and when the last session's ledger service ends.

One Claude Code session works on a project's record at a time; a second session is told that another holds it. A run is open until you end it, and a later session can resume it: `/arf:run` offers to. Once a run has ended nothing more can be done in it, apart from hiding it from the case UI or showing it again, and it can still be reported on, exported and replayed.

## Looking at cases in the browser

`arf-ui` shows the project's record in a browser: every case (a run) of the project, the running ones first and the completed ones below, and one page per case with its result, the evidence behind it, the path that led to it, your decisions, the cost in tokens, and the record's events. From a checkout, in the project:

```
uvx --from <checkout>/server arf-ui
```

It prints the page's address, on `127.0.0.1` only, and opens it. `--project <directory>` names a project other than the current directory, `--port <number>` names the port, and `--no-open` leaves the browser alone. It runs until interrupted.

The bar at the top of the page leads to four areas. **Cases** is the overview and the pages of the cases. The other three look across the project:

- **Activity**: the record's events across cases, newest first, each naming its cases and opening to its full JSON, with a choice of one case.
- **Statistics**: what each pack achieved and cost, with a row for all packs when there are several: cases, instances covered, results accepted, dead ends, defects, tokens, agent time and first and last activity; and the project's tokens by role, as a case's Cost section gives them. Scores are not added up across packs, since each pack defines its own.
- **Instance**: what the project holds. The store and how far the record's chain is verified, with the size on disk of the record, the artifacts and the service's copies of the packs; then each pack with its cases, events, records and artifacts (and how many of those artifacts another pack shares), and the size on disk of its directory under `packs/` and of its cases' directories under `runs/`. A pack opens to its cases. A pack whose directory under `packs/` is missing is marked "Source missing". When the record is kept in Cyoda, the database keeps the history of everything it has held, so the record's size on disk only grows.

It works with or without a session. Beside a running session it follows the record and shows new steps within a few seconds; alone, days later, it shows the cases as they were left. When the record is kept in Cyoda and no session runs, it starts the project's instance and stops it on exit; a session's instance it uses as it is and leaves running.

The page only reads. Decisions are answered in the session. A running case is marked "Ready for your decision" when the record shows that the next step is yours: a verified result that is the best of its instance and not yet accepted, a target with a checker draft and no frozen checker, or a branch target not yet approved. The mark is read from the state of the record, not from a question, so a verified result you leave unaccepted stays marked until the run ends.

A spike, or a run that went wrong, can clutter the overview. `/arf:hide-case <run id>` hides an ended case: it leaves the overview, Activity and Statistics of the case UI, and the "Show hidden cases" switch on those pages brings hidden cases back into view. Instance always lists hidden cases, marked "Hidden", since it shows what the project holds. `/arf:hide-case <run id> --show` shows a hidden case again. Only an ended run can be hidden. Nothing is deleted: a hidden case keeps its record, and can still be reported on, exported and replayed. Like your other decisions, the coordinator puts it to you and records your answer.

## Removing a pack

A pack whose work is finished, and whose result is published elsewhere, can be taken out of the project. `/arf:remove-pack <pack>` deletes the pack with everything it holds: its cases, the events and records of those cases, the artifact files that only this pack's records name, its directory under `packs/`, the framework's copy of it and its cases' directories under `runs/`. The Instance page shows what each pack holds; the plan the coordinator shows you says exactly what a removal would take. A pack with a case still open is not removed; end the case first.

The coordinator shows you the plan before it asks: the cases, the number of events and records, the files and their sizes, and how many artifact files stay because a remaining record names them. It also lists directories that look like the pack's working directories, named after one of its cases or targets, and asks which of them to delete as well; one you do not name stays. You confirm by typing the pack's name, and your answer is recorded in the removal itself.

A removal cannot be taken back. The record is rewritten without the pack's events, so reports and exports written earlier still replay on their own but no longer match the project's record, and an earlier export of another pack's case still holds this pack's events, since an export holds the whole log. When the record is kept in Cyoda, the pack's entities are deleted, but cyoda-go deletes logically: the instance's database keeps the history of what it held and does not shrink. A session attached to one of the pack's cases is attached to none afterwards, and the case UI reads the record again. A removal that is interrupted is completed the next time the project is opened. A path that could not be deleted is named for you to delete by hand.

Scores are shown under the pack's own name for its score. Tokens are recorded when an agent stops, so a running agent's tokens appear then.

## Cyoda

The ledger is kept in a local [cyoda-go](https://github.com/cyoda/cyoda-go) instance when the `cyoda` binary is on your `PATH` at the moment the project's record is first created, and in a plain event log file otherwise. Cyoda adds an entity database with a workflow state per record and a full audit history, so the run can also be inspected there. Both stores replay to the same state, and both export the same way. `ARF_STORE=file` or `ARF_STORE=cyoda` in the environment chooses the store when the record is first created; after that a record keeps its store, and `/arf:status` says which. Provisioning the instance also needs `openssl` on your `PATH`, for its signing key. A record kept in Cyoda needs `cyoda` on your `PATH` in later sessions too. The instance runs under `.arf/cyoda/` and stops with the session.

To install cyoda-go 0.9.1, the version the framework is tested with (the script needs [cosign](https://docs.sigstore.dev/cosign/system_config/installation/) and installs to `~/.local/bin`):

```
curl -fsSL https://github.com/cyoda/cyoda-go/releases/download/v0.9.1/install.sh | CYODA_VERSION=v0.9.1 CYODA_COSIGN_VERIFY=required sh
```

## Writing a pack

A problem pack describes one research problem: the question, its instances, how a candidate is checked and how results score. Packs live in `packs/<name>/` in the project. In a session, run:

```
/arf:pack my-problem
```

The skill works through the pack with you, writes it to `packs/my-problem/` and ends with the manifest validator. The checker is not written at this stage: it comes from the first run on the pack, where two agents write one each from the specification alone and you choose which to freeze. A pack can instead ship a frozen checker, recorded in its `pack.toml` with its hash and authors; the coordinator tells you when it does, and starting the run adopts it once it passes the pack's fixtures.

## Taking part in pequalnp

[pequalnp.com](https://pequalnp.com) cuts an attack on P vs NP into units of work. Its desk hands out one unit at a time to a GitHub account: one exact Lean 4 statement to prove. A proof counts when the project's own checker accepts it, sent as a pull request to `open-goat/pequalnp-proofs` from your fork. The pack `packs/pequalnp/` in the framework's repository does this from a project: one run takes a unit, has agents prove it, checks the proof with Lean, sends it as a pull request, hands the unit back when it cannot be proved, and takes the next, until you end the run. The pack's `SPEC.md` describes it in full.

Only units of kind `prove` are taken. The tier is the desk's level: `warmup`, `solid`, `hard` or `open`, or `any`, which asks at `solid`, then `hard`, then `warmup`, and takes the first unit offered, so a run need not be ended to try another level.

### Setup, once

You need `git`, `gh`, `curl`, `python3` and `bash`, and `elan` for Lean, on your `PATH`. The setup downloads Lean's Mathlib build, about 10 GB in all. In the project's directory:

1. On GitHub, as the account that is to take part: Settings, Developer settings, Personal access tokens, Tokens (classic), a new token with the scopes `repo`, `read:org` and `workflow`. Then `GH_CONFIG_DIR=<project>/workspace/gh gh auth login --with-token < <file holding the token>`. The `workflow` scope lets the pack push a unit's branch when your fork is behind a change to the proofs repository's GitHub workflows; without it GitHub refuses the push, and the sign-in `gh auth login` makes in a browser lacks it. The `workspace/gh` directory is the GitHub CLI's configuration for the pack: when it exists, every program the pack runs uses it, so you can take part under an account other than your default without switching accounts anywhere else. Without it, the pack uses your default sign-in.
2. In `<project>/workspace`: `GH_CONFIG_DIR=$PWD/gh gh repo fork open-goat/pequalnp-proofs --clone`. This puts your fork's clone at `workspace/pequalnp-proofs`, with `origin` pointing at the fork.
3. In the clone: `git config --local user.name` and `git config --local user.email`, with that account's no-reply address (`ID+LOGIN@users.noreply.github.com`; GitHub, Settings, Emails). Turn on "Keep my email addresses private" and "Block command line pushes that expose my email" there. The setup check refuses a clone whose `user.email` is not a no-reply address, unless you set `git config --local arf.pequalnp.publicEmail true` in the clone to say your address may be public.
4. Lean: install `elan`, then run `lake exe cache get` in the clone's `lean/` directory. It fetches several gigabytes. Nothing installs Lean or Mathlib again during runs. If the proofs repository moves its toolchain or its Mathlib pin, the pack takes no unit and asks you to run `tools/pnp.sh setup` in the clone, outside the sandbox, once.

A Claude Code session in a sandbox must be able to read the Lean toolchain under `~/.elan` and run it. Otherwise every `lake` call, the workers' and the checker's, fails with `could not create home directory: '~/.elan' ... File exists`. With macOS Seatbelt (Agent Safehouse among the tools that use it), these rules allow it:

```
(allow file-read* (subpath "/Users/<user>/.elan"))
(allow process-exec (subpath "/Users/<user>/.elan/toolchains"))
```

Git's credentials need no setup: the pack gives every git it runs the GitHub CLI's credential helper, with the same configuration directory, so a push uses the sign-in that `gh` uses.

To take part under your default sign-in, `gh` must already be signed in as that account, with a token that has the `workflow` scope (sign in with the token of step 1, without `GH_CONFIG_DIR`). There is no `workspace/gh`: make the `workspace` directory yourself, and run step 2 there without `GH_CONFIG_DIR=$PWD/gh`.

A session started with `GH_TOKEN` in its environment (a sandbox launcher that injects a token, for example) passes it on to the pack's commands, and `gh`, and git through it, use that token before any stored sign-in, `workspace/gh` included. The setup check names the credential in use, and refuses a token without the `workflow` scope.

Copy the pack into the project, as committed in the checkout, so that nothing the checkout's tests leave beside it (such as Python's `__pycache__`) is copied with it:

```
git -C <checkout> archive HEAD packs/pequalnp | tar -x -C <project>
```

The pack's setup check names what is missing: a program (`lake` among them), `gh` not signed in, a workspace that is not a git clone, git configuration the pack refuses (a `hook.*` entry in your global or system configuration among it; the pack's `SPEC.md`, section "The environment", lists them), an `origin` that is not your fork (the upstream repository itself, or a repository of an account other than the one `gh` acts as), a `user.email` that is not a no-reply address, no `user.name`, a token without the `workflow` scope, `lake --version` failing in the clone's `lean/` (Lean cannot run, as in a sandbox without the rules above), or no `tools/pnp.sh` in the clone. The coordinator runs it before it asks you to start, and if it is not met it tells you what is missing and stops. If it is met, the question to you names the GitHub login the run will act as, and the commit's name and no-reply address. Publishing checks the account, the fork and the email again before each pull request.

### Running it

Start in Claude Code with the desk's level as the tier:

```
/arf:run pequalnp --tier warmup
```

The first real unit is a public pull request from your account. Do it at level `warmup`, and watch it.

You decide once, when the run starts, whether verified proofs are accepted and sent without a question each, which is the standing acceptance. The coordinator puts it in the start decision and tells you what it covers: accepting and publishing. Changing the mode and ending the run stay yours. The pack ships its checker, a program that runs the site's own check and adds checks of the proof's statement and axioms, and starting the run adopts it once it passes the pack's fixtures; the coordinator tells you how it decides. If you say no, each verified proof comes to you as an ordinary acceptance, and is sent after you accept it.

A proof file may hold what the site's own rules allow; the pack's `SPEC.md`, section "The candidate", says what that is. The checker runs the site's own check and adds two of its own: that the theorem proves the unit's exact statement, and that the proof uses no axiom beyond Lean's standard three. A check can take up to the pack's `[checker] timeout_s` and sending a proof up to its `[publish] timeout_s`, both set in `packs/pequalnp/pack.toml`.

Before each unit the pack brings the clone's `main` up to date with the upstream repository, and runs the site's own script (`tools/pnp.sh` in the clone) as it finds it. A new version of the script is run as it arrives; each unit records the script it was taken with, and the coordinator tells you when it changes between units.

### What becomes public

- On your fork, a branch named after the unit, with one commit of the proof file. A branch that was pushed stays on your fork, public, when no pull request follows, for example when the desk withdrew the unit after the push.
- The pull request to `open-goat/pequalnp-proofs`, with the proof file, titled with the unit's ID, with the body `Lease: <lease ID>`.
- Your GitHub account name and picture, on the pull request and the commit.
- The commit's author name and email, as set in the clone (`user.name` and `user.email`).
- At the desk: the account's handle with each unit taken, the reason of each unit handed back, and the model name the site's client sends. The pack does not give the client a model name, so the desk sees `unknown`. When the desk refuses to renew a held unit's lease, the pack reads two of the desk's pages, with the unit's ID and the lease's ID, as `User-Agent: arf-pequalnp`, to learn whether the unit was settled.

### Stopping

Tell the coordinator to end the run. A run that holds a unit cannot end: the coordinator hands the unit back with an honest reason, or, when its proof is accepted and not yet sent, runs the sending again first. A unit handed back is released to the desk, and a release that fails is still recorded as handed back, with the lease running out at the desk. The desk does not offer a unit handed back as `other` or `out_of_time` again for an hour. When the proofs repository carries a stop notice, the run takes no more units, and the coordinator tells you what the notice says; end the run, and start another once the notice is gone. If the session ends while a unit is held, its lease runs out at the desk.

The project's verdicts arrive as comments on your pull requests, on GitHub. The run does not read them back: the record holds the pull request's address, and the check the run made, which runs on your machine with your Lean and Mathlib build, is not the project's own.

## Taking part in the rare-diseases map

[pequalnp.com](https://pequalnp.com)'s rare-diseases map lists approved drugs that researchers could study for rare diseases, built from small units of reading. Its desk hands out one unit at a time: a short passage from an open-access paper (or a whole paper) and a question about it, answered with one JSON file that says only what the passage says. The pack `packs/raredx/` in the framework's repository does this from a project: one run takes a unit, has an agent answer it and a referee read the answer against the passage, checks it with the site's own script, sends it to the desk, hands the unit back when it cannot be answered honestly, and takes the next, until you end the run. The pack's `SPEC.md` describes it in full.

The map holds unproven research leads, for researchers. It is not medical advice, and no answer may read as advice.

The tier is the desk's level: `warmup`, `solid`, `hard` or `open` takes any kind of unit; `warmup-link`, `solid-extract`, `hard-verify` and so on take one kind (`link`, `extract`, `review`, `verify`, `read`).

### Setup, once

You need `git`, `curl`, `python3` and `bash` on your `PATH`. The GitHub CLI `gh` is optional: signed in, it gives the desk your GitHub handle and can link your credit to your account. In the project's directory:

1. Optional: `GH_CONFIG_DIR=<project>/workspace/gh gh auth login`, signed in as the GitHub account that is to take part. When `workspace/gh` exists, every program the pack runs uses it; without it the pack uses your default sign-in, or none.
2. `git clone https://github.com/open-goat/rare-diseases <project>/workspace/rare-diseases`. A plain clone: no fork. Keep it: the site's script keeps your contributor key in it (`.pnp/key`), and a new clone makes a new key.

Copy the pack into the project, as committed in the checkout:

```
git -C <checkout> archive HEAD packs/raredx | tar -x -C <project>
```

The pack's setup check names what is missing: a program, a workspace that is not a git clone, an `origin` that is not `open-goat/rare-diseases`, a clone that has answered under another handle than the one `gh` acts as, or no `tools/rare.sh`. The coordinator runs it before it asks you to start.

### Linking your name

After the first answer the desk takes, the site's script can link the clone's contributor key to the GitHub account `gh` is signed in as. You choose once for the project; the choice is kept in the clone's own configuration:

```
git -C <project>/workspace/rare-diseases config --local arf.raredx.link off   # or on
```

- `off`, the default: no gist is made. Your credit accrues under the key and shows under an anonymous name made from it. You can link later with `tools/rare.sh link` in the clone.
- `on`: after the first accepted answer the script makes one secret gist on the account `gh` is signed in as, holding a one-time code, which pequalnp.com reads once to link the key to that account. Your credit still shows under the anonymous name until you run `tools/rare.sh link --show`.

Until you have chosen, the coordinator asks at the start of a run and records your answer with that command; later runs only state it. You change it with the same command at any time. When the script links the key, the coordinator tells you what it printed.

### Running it

Start in Claude Code with a tier:

```
/arf:run raredx --tier warmup
```

The start question lists what you agree to: your own model usage, which may cost you money (the site charges nothing and pays nothing; agree a limit with the coordinator, a number of units or a time); what is sent; what becomes public; the CC BY-SA 4.0 licence of your answers; and what is written on your machine. You decide once whether checked and reviewed answers are sent without a question each, which is the standing acceptance. Start the first run at `warmup` without it, and read what is sent.

Every answer is checked by the site's own script (`tools/rare.sh check`, which sends nothing), with a few rules of the site's procedure added, and read by one referee against the passage: only what the passage says, exact quotes, no doses, no advice, the right ids. Before each unit the pack brings the clone's `main` up to date and runs the script as it finds it; each unit records the script it was taken with. The pack makes at most one call to the desk every three seconds.

### What is sent, and what becomes public

- To pequalnp.com: your handle (the `gh` login, or one made from the key), the model name `unknown`, each answer, the reason of each unit handed back, and your contributor key as a header (the site keeps only its sha256). The desk sees the IP address the requests come from and keeps a daily hash of it. For a READ unit the script fetches the paper from Europe PMC or NCBI PMC. With linking `on`, one secret gist on your account.
- Public: your work, under an anonymous name made from the key, never under your handle until you link the key and choose to show a name. Never the key. Answers are never shown raw.
- On your machine: the clone, and the script's files under `.pnp/` in it.
- To have your handle or answers removed, or to report a problem: hello@opengoat.com.

### Stopping

Tell the coordinator to end the run. A run that holds a unit cannot end: the coordinator hands the unit back (`out_of_time` or `other`), or, when its answer is accepted and not yet sent, runs the sending again first. A unit handed back is released to the desk. When the rare-diseases repository carries a stop notice, or the desk answers that a unit is gone, the run takes no more of that work, and the coordinator tells you what it says. If the session ends while a unit is held, its lease runs out at the desk after 20 minutes.
