# agentic-research-framework

A Claude Code plugin for agentic research with independent verification. Your session becomes a coordinator that runs competing lines of inquiry through worker subagents and keeps a ledger of every attempt. A claim is accepted only after a checker that was written blind and frozen before the claim existed has passed the exact revision. Each research problem plugs in as a self-contained **problem pack**. The question may drift during a run, but the score may not.

The framework is modelled on Anthropic's August 2026 zeta experiment. The brief gives the case, the rules and the evaluation. The design describes the plugin.

**Status:** the ledger server, the launcher, setup and the plugin are built and tested. The server runs outside the session, identifies the session by its operating-system process, takes each caller's role from Claude Code's own hook reports, and runs checks from its own copies of packs and checkers in an execution sandbox. It keeps the ledger in a local [cyoda-go](https://github.com/cyoda/cyoda-go) instance under JWT auth, which it starts as its child and alone holds the credentials for; a file-based ledger is the other store. The plugin holds the MCP entry, the hook declarations, the worker, referee and checker-author agents, and the skills `/arf:run`, `/arf:status`, `/arf:pack` and `/arf:conformance`. Two layers of the conformance suite are built and run in CI: the server layer, whose whole runs go through both stores, and the report, sandbox and setup layer. The session layer, which a person runs in a real session with `/arf:conformance`, is written and has not been run, and the covering-designs smoke tier has no frozen checker yet. See [Next steps](#next-steps).

## Layout

```
bin/
  arf-setup             Installs the server, the launcher and the plugin, then runs `arf setup`
docs/
  USING.md              How to install, start a session, write a pack and run research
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
server/                 The Python package, run with uv and installed by bin/arf-setup
  arf/ledger/           Entity model, attempt workflow and binding rule, and the file-based
                        ledger with a hash-chained, replayable export
  arf/cyoda/            The ledger kept in a local cyoda-go instance: the instance, its client,
                        and the entity models and workflows
  arf/launcher.py       `arf`: starts the server and a session with the plugin loaded, and `arf setup`
  arf/serverd.py        `arf-server`: the ledger server process, with its data directory and
                        control socket
  arf/app.py            The HTTP application: MCP tools and hook reports, from the session only
  arf/tools.py          The ledger's MCP tools
  arf/identity.py       Tells the registered session's process from any other
  arf/reports.py        Caller identity from hook reports
  arf/usage.py          Token usage from transcripts
  arf/service.py        The role-facing service: one method per ledger tool
  arf/pack.py           Pack manifests and the manifest validator
  arf/registry.py       The server's registered copies of packs
  arf/verifier.py       Runs a frozen checker on the exact bytes of a candidate
  arf/sandbox.py        The execution sandbox for checkers and other agent-written programs
  arf/selftest.py       Runs a pack's fixtures against any oracle or checker
  arf/crosscheck.py     Compares two independently written checkers case by case
  arf/plugin/           The Claude Code plugin the launcher loads:
    .claude-plugin/       plugin.json
    .mcp.json             The ledger server's localhost address
    hooks/hooks.json      HTTP hooks that report to the ledger server
    agents/               worker, referee and checker-author
    skills/               run, status, pack and conformance
  tests/                Unit tests, the server-layer conformance suite and a toy pack
```

## Getting started

Requires Python 3.11 or later, [uv](https://docs.astral.sh/uv/), Claude Code and `cyoda` 0.9.1 on your `PATH`. [`docs/USING.md`](docs/USING.md) covers each step in full, including what a session sandbox adds. To install `cyoda` (the script needs [cosign](https://docs.sigstore.dev/cosign/system_config/installation/) and installs to `~/.local/bin`):

```
curl -fsSL https://github.com/cyoda/cyoda-go/releases/download/v0.9.1/install.sh | CYODA_VERSION=v0.9.1 CYODA_COSIGN_VERIFY=required sh
```

Install the server, the launcher and the plugin, record the command you start Claude with, and provision the ledger's Cyoda instance in the data directory (`~/.local/share/arf/cyoda`). `store = "file"` in `config.toml`, or `bin/arf-setup --store file`, keeps the ledger in a file instead and needs no Cyoda.

```
bin/arf-setup
```

Start a research session in a project whose `packs/` directory holds a pack. The plugin is loaded only into sessions started this way; it is never enabled in Claude Code's settings.

```
arf
```

In the session, write a new pack with `/arf:pack <name>`, start a run with `/arf:run <pack> [--tier T]`, and see where it stands with `/arf:status`.

Outside the session, `arf status` shows the server, the ledger store with its Cyoda process, and whether the ledger has halted; `arf reopen` opens a halted ledger again from its store, and `arf stop` stops the server and Cyoda with it.

To work on the framework itself, run the tests from the repository root. They are deterministic and involve no model. Tests that need `cyoda` are skipped when it is not on `PATH`.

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

1. **Freeze a checker** for the smoke tier of the covering-designs pack.
2. **Run the session layer of the conformance suite** in a sandboxed session, and keep its outcomes.
3. **Pilot B calibration:** pin the baseline (the Zenodo version DOI and the Covering Repository snapshot date), choose the no-model solver and the three calibration cells, and write the preregistration before tier 2.
4. **Choose and run a second pack** of a different shape on the unchanged core.

## License

MIT. See [`LICENSE`](LICENSE).
