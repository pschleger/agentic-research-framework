# agentic-research-framework

A Claude Code plugin for agentic research with independent verification. Your session becomes a coordinator that runs competing lines of inquiry through worker subagents and keeps a ledger of every attempt. A claim is accepted only after a checker that was written blind and frozen before the claim existed has passed the exact revision. Each research problem plugs in as a self-contained **problem pack**. The question may drift during a run, but the score may not.

The framework is modelled on Anthropic's August 2026 zeta experiment. The brief gives the case, the rules and the evaluation. The design describes the plugin.

**Status:** design stage. The brief, the plugin design, the pack specs and fixtures, the fixture runner and a file-based ledger exist. The plugin itself is not built yet. See [Next steps](#next-steps).

## Layout

```
docs/
  BRIEF.md              The framework: case study, roles, acceptance rules, packs, drift, ledger, evaluation
  superpowers/specs/    The plugin design
  ledger-cyoda.md       How the ledger uses cyoda-go
packs/
  covering-designs/     Pilot B: tests whether coordination improves a search
    SPEC.md             Problem, tiers, and the checker spec
    pack.toml           Pack manifest
    fixtures/           17 checker test cases
  event-totals/         Pilot A: a candidate second pack, where candidates are programs
    SPEC.md             Problem, recovery contract, and the reference-oracle spec
    pack.toml           Pack manifest
    fixtures/           20 oracle test cases
tools/
  run_fixtures.py       Runs a pack's fixtures against any oracle or checker
ledger/
  interface.py          The ledger interface
  guards.py             Attempt workflow and the binding rule, independent of the store
  filestore.py          File-based ledger with append-only export and replay
  tests/                Tests for the binding rule, role checks and replay
```

## Getting started

Requires Python 3.11 or later. The ledger tests need pytest.

```
python3 -m pip install pytest
python3 -m pytest -q ledger/tests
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

1. **Run the four spikes** in the design, section 11, starting with a local cyoda-go under JWT auth.
2. **Build the plugin core:** the ledger service, hooks, role instructions, setup, and the smoke tier of the covering-designs pack.
3. **Pass the conformance suite** and set up CI.
4. **Pilot B calibration:** pin the baseline (the Zenodo version DOI and the Covering Repository snapshot date), choose the no-model solver and the three calibration cells, and write the preregistration before tier 2.
5. **Choose and run a second pack** of a different shape on the unchanged core.

## License

MIT. See [`LICENSE`](LICENSE).
