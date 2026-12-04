---
name: pack
description: Write a new problem pack into the project's packs/<name>/ directory with the owner, ending with the manifest validator.
argument-hint: <name>
disable-model-invocation: true
---

# Writing a problem pack

A problem pack holds everything specific to one research problem: the question, its instances, how a candidate is checked and how results score. The framework's core contains no problem logic. It fills the checker's command template with an instance's parameters, runs the checker, and maps its exit code to a verdict. So whatever the core needs to know about the problem has to be written down in the pack.

Write the pack named in the arguments (`/arf:pack <name>`) into `packs/<name>/` in the project, together with the owner. Take the parts below in whatever order the problem suggests, and write files as decisions settle. Ask the owner wherever the choice is theirs: what counts as success, which instances matter, what is held out.

**The checker itself is not written here.** It comes from the checker-first process in a run: two `arf:checker-author` agents each write one from the specification alone, before any candidate exists, the ledger service compares them, and the owner freezes one. A checker written alongside the pack, by someone who knows the intended answers, could share their blind spots. What this skill produces is what the checker authors and the workers need: a specification precise enough to implement, fixtures that test an implementation, and the manifest.

Two packs in the framework's repository serve as worked examples: `server/tests/fixtures/toy-pack/`, the smallest complete pack, and `packs/covering-designs/`, a real one.

## Layout

```
packs/<name>/
  pack.toml          the manifest
  SPEC.md            the problem, the claim's format and the checker's specification
  fixtures/<case>/   one folder per checker test case: case.toml, input files, expected.json
  baseline/          starting artifacts, if instances have them
```

## The target statement and claim format

`[pack]` holds the pack's `name`, which is also its directory's name and the name runs use, its `version`, and `spec`, the specification's file name. `[target]` holds:

- `statement`: the question, in one or two sentences, as the run is scored against it.
- `claim_format`: what a candidate is, for example "A text file holding one integer" or "A design file in the format of SPEC.md, B.2, with its cell."
- `version`: an integer. A frozen checker belongs to one target version, so changing what the checker must do means a new version.

`SPEC.md` states the problem, the exact format of a candidate, and the checker's specification: its inputs, every condition it checks, the JSON object it prints, and the exit code for each outcome. Write it so that two people implementing it independently would produce checkers that agree on every input; each ambiguity left in it becomes a disagreement the owner has to settle later. Include the baseline, meaning what is already known, with sources, and give it a revision in `[baseline] revision` if it can change.

## Instances, parameters and tiers

Each tier is a table `[tiers.<tier>]` with a list of instances:

```toml
[tiers.smoke]
instances = [
  { id = "c-5-3-2", params = { cell = "5,3,2", size_to_beat = 5, lower = 4 }, starting = "baseline/starting/smoke-5-3-2.txt" },
  { id = "c-7-3-2", params = { cell = "7,3,2", size_to_beat = 9, lower = 7 }, starting = "baseline/starting/smoke-7-3-2.txt" },
]
```

An instance has an ID unique across the pack, a table of parameters, and optionally a starting artifact, a file in the pack that workers begin from. The core passes the parameters to the checker through the command template and never interprets them. A tier may set `required_reviews` to override the pack's `[review] required`. A small `smoke` tier, solvable in seconds, lets a person try the pack end to end and run the conformance suite on it.

## The checker's command and exit codes

```toml
[checker]
command = ["python3", "{checker}", "--beat", "{beat}", "--floor", "{floor}", "--candidate", "{candidate}"]
path = "checker.py"
sha256 = ""
score_field = "score"

[checker.exit_codes]
0 = "accepted"
1 = "unmet"
2 = "rejected_with_counterexample"
3 = "malformed"
4 = "alarm"
```

- `command` is an argv list, never a shell line, and each element stays one argument whatever a parameter contains. It must use `{checker}`, the checker's file, and `{candidate}`, the candidate's file. `{pack}` is the pack's directory, `{heldout}` the pack's held-out data (it needs a `[heldout]` table), and every other placeholder must be a parameter of every instance. The checker runs in an empty temporary directory with a minimal environment, so the command names its interpreter, or runs `{checker}` directly as a program with a `#!` line.
- `path` is where the frozen checker will live in the pack once one is frozen and shipped. Leave `sha256` empty until then. A pack that ships a frozen checker records its hash in `sha256` and the IDs of the agents who wrote it in `authors`.
- `score_field` names the key of the checker's output that holds the score, if results are scored.
- `[checker.exit_codes]` maps each exit code to a verdict of the core: `accepted`, `unmet` (valid, but the claim is not met), `rejected_with_counterexample`, `malformed`, `alarm` (something that should be impossible, such as a result below a proven bound) or `error`. An exit code not in the map counts as `error`.

## Fixtures and negative controls

`[self_test] fixtures = "fixtures"` names the fixture directory. Every checker draft is run on all the fixtures before it can be frozen, and must pass every one. Each case is a folder holding:

- `case.toml`, with a `description`, the `args` that follow `{checker}` in the command, where `{dir}` stands for the case's folder, and the `expected_exit` code:

  ```toml
  description = "Below the number to beat"
  args = ["--beat", "10", "--floor", "3", "--candidate", "{dir}/candidate.txt"]
  expected_exit = 0
  ```

- the input files the arguments name, such as `candidate.txt`;
- `expected.json`, the keys the checker's JSON output must contain, with equal values. Other keys in the output are ignored.

Cover every exit code, the boundaries between outcomes, and malformed input. Include negative controls: candidates that look right but must be rejected, the kind of mistake a careless checker or a hopeful worker would let through. List them in `[self_test] negative_controls`. Work out each expected output by hand or by an independent method, and say how in the case's description or in the specification, because the fixtures are what an implementation is judged by.

## Units from a source, a standing acceptance, publishing and a workspace

A pack whose units of work come from an outside source, rather than from a list, declares it in optional tables. A run on such a pack takes units one at a time (see the run skill). Every command is an argv list, and each element stays one argument whatever a value contains.

A tier then names the source's parameters instead of listing instances: `[tiers.<tier>] source = { level = "warmup" }`. Its values are given to the source's `next` command as placeholders.

```toml
[source]
next = ["python3", "{pack}/desk.py", "next", "--workspace", "{workspace}", "--level", "{level}"]
beat = ["python3", "{pack}/desk.py", "beat", "--workspace", "{workspace}", "--unit", "{unit}"]
release = ["python3", "{pack}/desk.py", "release", "--workspace", "{workspace}", "--unit", "{unit}", "--reason", "{reason}"]
beat_interval_s = 300
timeout_s = 480
id = "^L-[a-z]+-[0-9]+$"
reasons = ["missing_lemma", "out_of_time", "other"]
env = ["HOME"]

[source.params]
file = "^lean/[A-Za-z0-9_/]+[.]lean$"
```

- `[source]` holds `next`, `beat` and `release`, the commands the service runs (agents never do). Each prints one JSON object. `next` gives `{"unit": {"id", "params", "text", "lease", "revision"}}`, or `{"unit": null, "retry_after_s": N}` when none is available, or `{"unit": null, "stop": reason}` when the source tells the run to stop for everyone. A unit's `revision` is what the source says about its own version (for example the script it ran); the service keeps it with the unit and shows it as quoted material. `beat` gives `{"lease": "held" | "withdrawn" | "stop" | "not_renewed", "reason": text}`, and may add `expires_at`; `stop` is the source's stop for everyone. `release` gives `{"released": bool, "detail": text}`. `beat_interval_s` (default 300), `timeout_s` (default 120) and `reasons`, the reasons a unit may be handed back with, are optional; the service hands a unit back itself with `other` when the pack lists it, and otherwise with the last reason, so include `other`. `next` may use `{pack}`, `{workspace}` and the keys every sourced tier gives; `beat` adds `{unit}`, `release` adds `{unit}` and `{reason}`.
- `id` is a pattern a unit's ID must match in full, and `[source.params]` gives one pattern for each parameter a unit carries. A unit whose ID or parameters do not match, or that carries one not declared, is refused, because they reach command lines and paths. The unit's `text` is shown to agents as quoted material.
- `[acceptance]` with `standing = true` permits the owner to give a standing acceptance when starting a run: the service then accepts each result its check verifies on the scoring target, and publishes it, without a question per result.
- `[publish]` names the command that publishes an accepted result: `command` with `{pack}`, `{workspace}`, `{unit}` and `{candidate}`, and `timeout_s` (default 600). It prints `{"reference": text or null, "detail": text}`; the publication succeeded when it gives a reference, whatever its exit code, and may add `settled` (exit 0 with no reference) to say that the unit is not open at the source. The command may be run again for a result it already published, so it looks for what it published for the unit first and reports that reference.
- `env` in `[source]`, `[publish]` and `[checker]` lists the environment variables the commands are given besides `PATH` and `TMPDIR`; nothing else of the service's environment reaches them. `[source] env` also covers the precondition. `[checker] timeout_s` sets a check's time limit (default 600).
- `[workspace]` names a directory in the project, outside the pack, that the commands use as `{workspace}`: `path`, relative to the project directory, and optionally `revision`, a command that prints its version, recorded with each check. It is not copied into the run's pack copy.
- `[precondition]` names a `command` that prints one JSON object and exits 0 when the setup holds. It runs when a run starts, and a run does not start when it fails; its answer is recorded with the run. The coordinator can run it without starting anything (`check_setup`), to tell the owner what it reports before the start decision.

## Score, review and access

- `[score]`: `per_instance` says what the number is, `aggregate` how instances combine (`sum`, `min` or `max`), and `better` which direction wins (`lower` or `higher`).
- `[review]`: `required` is the number of referee reviews a candidate needs before it can be verified, `0` for none. `reproduce` is an optional argv template that the ledger service runs when a referee files a defect, with `{candidate}`, `{trace}` (the referee's minimal trace), `{checker}` and `{pack}`; a non-zero exit means the defect reproduced. Without it, filed defects are never marked reproduced.
- `[access]`: `agents_read` and `agents_run` list what agents may read and run, `agents_write` what they may write (normally nothing), and `withheld` what is kept from them.
- `[inputs]` (optional) records the data, tools, solvers and network policy agents may use.
- `[heldout]` (optional) declares held-out data: data the checker tests candidates on and agents are not shown. `path` is the directory that holds it, relative to the pack's directory or absolute. Keep it outside the pack's directory, because a run copies the whole pack into its record and its exports, and say in agents' briefs that it is not theirs to read. The checker reads it through `{heldout}`. An export does not contain it: a reviewer who has it gives its directory to `arf-replay --heldout`.

## Validating

Call the ledger tool `status`: it lists every pack under `packs/`, with each problem the manifest validator finds in one that cannot be used. Fix every problem it reports and call it again until the pack is listed without problems. From a checkout of the framework, the same validator runs as:

```
uv run --project <checkout>/server arf-pack-validate packs/<name>
```

A run on the pack, `/arf:run <name>`, then starts with the checker-first process, unless the pack ships a frozen checker.
