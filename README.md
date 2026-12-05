# agentic-research-framework

A Claude Code plugin for agentic research with independent verification. In a project that holds a problem pack, your session becomes the coordinator of a research run: it pursues competing lines of inquiry through subagents, talks the work through with you in plain language, and keeps a record of every attempt. A claim is verified only when the ledger service's own check passes the exact revision, using a checker written independently and frozen before the claim existed; it becomes final once you accept it. Each run leaves a record from which its results can be explained and every check run again. Each research problem plugs in as a self-contained problem pack. The framework is modelled on Anthropic's August 2026 zeta experiment; [`docs/BRIEF.md`](docs/BRIEF.md) gives the case, the rules and the evaluation, and the [design](docs/superpowers/specs/2026-11-28-plugin-core-design.md) describes the plugin.

## Install

Requires Claude Code, [uv](https://docs.astral.sh/uv/) and `python3`. Add the repository as a plugin marketplace once, then install the plugin from each research project's directory:

```
claude plugin marketplace add <repository>
claude plugin install arf@arf --scope local
```

`--scope project` instead shares the setting with collaborators through the project's repository.

Then open Claude Code in the project and run `/arf:run <pack>`. [`docs/USING.md`](docs/USING.md) covers a first run, the decisions you will be asked to make, reports, replaying a result, writing a pack and taking part in pequalnp.com.

## Layout

```
.claude-plugin/         plugin.json (with the ledger's MCP server) and marketplace.json
.github/workflows/      ci.yml: the test suite on Linux and macOS
agents/                 worker, referee and checker-author: the plugin's subagents
skills/                 run (the coordinator), status, pack, report, hide-case and remove-pack
hooks/                  hooks.json; stamp.py, which names the caller of each ledger call,
                        and inbox.py, which hands the owner's messages and agents' usage over
docs/
  USING.md              How to install, run, report, replay, write a pack and take part in
                        pequalnp
  BRIEF.md              The framework: case study, roles, acceptance rules, packs, ledger,
                        evaluation
  superpowers/          The plugin's design and implementation plans
  ledger-cyoda.md       How the ledger uses cyoda-go
  research/             Prior art and platform notes
  spikes/               Spike records: hook-identity and usage-capture bear on the plugin as
                        built (the role stamp, and usage read from transcripts); the others
                        record experiments with mechanisms the plugin does not use
packs/
  covering-designs/     Pilot B: tests whether coordination improves a search
  event-totals/         Pilot A: a candidate second pack, where candidates are programs
  pequalnp/             Takes the units pequalnp.com's desk hands out, proves each in Lean
                        and sends it as a pull request
server/                 The Python package, run with uv
  arf/mcp_server.py     arf-mcp: the ledger service as the session's stdio MCP server
  arf/project.py        The project's run record in .arf/, and its store
  arf/tools.py          The ledger's tools, with their arguments
  arf/service.py        The service: one method per tool, the workflow rules and checks
  arf/ledger/           Entity model, attempt workflow and binding rule, and the file store
                        with its hash-chained, replayable event log
  arf/cyoda/            The ledger kept in a local cyoda-go instance
  arf/inbox.py          Reads what the hooks hand over
  arf/usage.py          Token usage from transcripts
  arf/pack.py           Pack manifests and arf-pack-validate
  arf/registry.py       The service's copies of packs
  arf/units.py          A run's units from a pack's source: taking, the beat, handing back
  arf/publish.py        The standing acceptance's settling and the pack's publish step
  arf/verifier.py       Runs a frozen checker on the exact bytes of a candidate
  arf/selftest.py       arf-selftest: runs a pack's fixtures against a checker
  arf/crosscheck.py     Compares two checker drafts case by case
  arf/replay.py         arf-replay: runs every check of an export again
  arf/report.py         arf-report: writes a run's report from its export
  arf/figures.py        Best results, score and coverage, for the service and the UI
  arf/ui/               arf-ui: a project's cases in the browser, read-only
  tests/                The test suite, with the toy pack in fixtures/toy-pack
LICENSE                 MIT
```

## Working on the framework

The tests are deterministic and involve no model; those that need `cyoda` are skipped when it is not on `PATH`. From the repository root, with `-n auto` running them on every core:

```
uv run --project server pytest -q -n auto
```

## License

MIT. See [`LICENSE`](LICENSE).
