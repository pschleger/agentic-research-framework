# agentic-research-framework

A Claude Code plugin for agentic research with independent verification. Your session becomes a coordinator that runs competing lines of inquiry through worker subagents and keeps a ledger of every attempt. A claim is accepted only after a checker that was written blind and frozen before the claim existed has passed the exact revision. Each research problem plugs in as a self-contained **problem pack**. The question may drift during a run, but the score may not.

The framework is modelled on Anthropic's August 2026 zeta experiment. The brief gives the case, the rules and the evaluation. The design describes the plugin.

**Status:** the ledger service core is built and tested on the file-based ledger, with the server layer of the conformance suite running in CI. The brief, the plugin design, and the pack specs and fixtures exist. The design's mechanisms are confirmed by the spikes in `docs/spikes/`. The plugin around the core (server process, Cyoda store, hooks, launcher, role instructions, setup) is not built yet. See [Next steps](#next-steps).

## Layout

```
docs/
  BRIEF.md              The framework: case study, roles, acceptance rules, packs, drift, ledger, evaluation
  superpowers/specs/    The plugin design
  ledger-cyoda.md       How the ledger uses cyoda-go
  spikes/               Findings of the spikes that confirmed the design's mechanisms
packs/
  covering-designs/     Pilot B: tests whether coordination improves a search
    SPEC.md             Problem, tiers, and the checker spec
    pack.toml           Pack manifest
    fixtures/           17 checker test cases
  event-totals/         Pilot A: a candidate second pack, where candidates are programs
    SPEC.md             Problem, recovery contract, and the reference-oracle spec
    pack.toml           Pack manifest
    fixtures/           20 oracle test cases
server/                 The ledger service core, a Python package run with uv
  arf/ledger/           Entity model, attempt workflow and binding rule, and the file-based
                        ledger with a hash-chained, replayable export
  arf/pack.py           Pack manifests and the manifest validator
  arf/selftest.py       Runs a pack's fixtures against any oracle or checker
  arf/verifier.py       Runs a frozen checker on the exact bytes of a candidate
  arf/crosscheck.py     Compares two independently written checkers case by case
  arf/service.py        The role-facing service: one method per ledger tool
  tests/                Unit tests, the server-layer conformance suite and a toy pack
```

## Getting started

Requires Python 3.11 or later and [uv](https://docs.astral.sh/uv/). Run every command from the repository root. The tests are deterministic and involve no model.

```
uv run --project server pytest -q
```

Check that a pack's manifest conforms to the schema:

```
uv run --project server arf-pack-validate packs/covering-designs
```

Run a pack's fixtures against an oracle or a checker written from its spec:

```
uv run --project server arf-selftest packs/covering-designs -- path/to/checker
uv run --project server arf-selftest packs/event-totals -- python3 path/to/oracle.py
```

The runner prints PASS or FAIL for each case with the differences, and exits non-zero if any case fails.

## Ground rules

These come from the acceptance rules in the brief, section 2.

- **Checkers are written blind and frozen first.** A checker is written from its spec alone by agents that have seen no candidate work, and frozen before any candidate exists for its target. Two authors write it independently and the versions are cross-checked.
- **Read and run, never write.** Agents may read and run checkers and fixtures. They never get write access to them, to the acceptance rules or to held-out data.
- **Only the ledger service verifies.** It runs the frozen checker on the exact revision. Accepting a result needs the owner's own confirmation.
- **Keep held-out data elsewhere.** Store reserve designs and held-out traces outside anything agents can read.
- **The rest is open.** How the research is conducted is the coordinator's judgement under the owner's steering.

## Next steps

1. **Build the plugin around the ledger service core:** the server process with session identity, the execution sandbox, the Cyoda store with replay parity, hook reports, the launcher and setup, and the role instructions. Freeze a checker for the smoke tier of the covering-designs pack.
2. **Pass the remaining layers of the conformance suite.**
3. **Pilot B calibration:** pin the baseline (the Zenodo version DOI and the Covering Repository snapshot date), choose the no-model solver and the three calibration cells, and write the preregistration before tier 2.
4. **Choose and run a second pack** of a different shape on the unchanged core.

## License

MIT. See [`LICENSE`](LICENSE).
