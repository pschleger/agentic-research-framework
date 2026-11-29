# Prior art and platform notes

Findings as of 2026-11-28 that the plugin design rests on. Each item says how it was established: **read** (source or documentation read directly), **reported** (from a secondary source or search result), or **untested** (documented or inferred, not yet tried). The spikes in `docs/superpowers/plans/2026-11-28-ledger-core.md` test the untested items that matter.

## 1. Claude Code as the platform

Documentation root: `https://code.claude.com/docs/en/`.

**Hooks and agent identity** (`hooks.md`, read)
- Hooks that fire inside a subagent receive `agent_id` and `agent_type`. No parent-session field is documented.
- `SubagentStart` receives `agent_id` and `agent_type` and can add `additionalContext`. It cannot block.
- `SubagentStop` receives `agent_id`, `agent_type`, `agent_transcript_path` and `last_assistant_message`. It carries no usage fields.
- `PreToolUse` can return `hookSpecificOutput.updatedInput`, which replaces the whole input object. Whether this applies to MCP tools is not stated. Untested.
- `PreToolUse` with matcher `Agent` sees the prompt sent to a subagent, which is the only content a subagent receives.

**MCP servers** (`mcp.md`, `sub-agents.md`, read)
- No agent identity is sent to an MCP server. Subagents inherit the parent's MCP tools, narrowed by `tools` and `disallowedTools`.
- A tool whose definition sets `_meta["anthropic/requiresUserInteraction"]: true` prompts the person on every call, including in `acceptEdits`, `auto` and `bypassPermissions`. Allow rules and hooks do not skip it. In `-p` with nobody to answer, the call is denied. Untested with the Python SDK.
- MCP elicitation is supported. In `-p` with no handler it is cancelled.

**Plugin limits** (`sub-agents.md`, `plugins/components.md`, `plugins/manifest-reference.md`, read)
- Plugin-shipped agents honour `tools`, `disallowedTools`, `model`, `effort`, `maxTurns`, `isolation`. They ignore `permissionMode`, `hooks` and `mcpServers`.
- A plugin can bundle `skills/`, `agents/`, `commands/`, `hooks/hooks.json`, `.mcp.json`, `bin/` (added to the Bash PATH), `monitors/`, `workflows/`. It cannot ship permission or sandbox settings; those go in the project's `.claude/settings.json`.
- `${CLAUDE_PLUGIN_ROOT}` changes on update. `${CLAUDE_PLUGIN_DATA}` (`~/.claude/plugins/data/<id>/`) survives updates. `${CLAUDE_PROJECT_DIR}` is the project root.
- Python packaging for a plugin's MCP server is not documented. The documented dependency pattern is a `SessionStart` hook installing into `${CLAUDE_PLUGIN_DATA}`.

**Permissions and sandbox** (`permissions.md`, `sandboxing.md`, read)
- An `Edit(path)` deny rule blocks Edit and Write. A `Read(path)` deny rule blocks reads and writes. Grep and Glob get best-effort checks.
- Sandbox `filesystem.denyRead` and `denyWrite` apply to Bash processes only.
- An MCP server process is not inside the session's sandbox.

**Usage** (`monitoring-usage.md`, `sub-agents.md`, `agent-sdk/cost-tracking.md`, read)
- Subagent transcripts are at `~/.claude/projects/{project}/{sessionId}/subagents/agent-{agentId}.jsonl`, deleted after `cleanupPeriodDays` (default 30). Their usage schema is untested.
- With `CLAUDE_CODE_ENABLE_TELEMETRY=1`, `api_request` events carry token counts, `agent_id` and `parent_agent_id`. On metrics, custom agent names collapse to `"custom"`.

**Long runs** (`agent-teams.md`, `workflows.md`, `headless.md`, read)
- Agent teams are experimental, let teammates message each other, and do not survive `/resume`. Not suitable where referees must stay blind.
- Reports of `isolation: "worktree"` leaking writes into the parent checkout exist. Reported, not checked.

## 2. Plugins that orchestrate agents

**Anthropic `math-proof`** (read, installed at `~/.claude/plugins/marketplaces/claude-plugins-official/plugins/math-proof/`). The closest existing design. A skill orchestrates; `agents/math-proof-judge.md` and `-worker.md` define roles; waves launch in one message; agents are never resumed; state lives in run-folder files (`state.md`, an append-only `ledger.md`); a script (`ledger.py`) makes the mechanical decisions; two checkers work blind.

**superpowers 7.0.0** (read, `~/.claude/plugins/cache/superpowers-dev/superpowers/7.0.0/`)
- No `agents/` directory. Subagents are general-purpose agents given a prompt template.
- Briefs pass file paths, not content. Workers write a report file and return under 15 lines with a status word.
- A fresh reviewer sees the brief, the report and a diff, never session history.
- One reviewer per task, and implementers run serially. It has no blind multi-referee pattern.
- A script appends a completion line to the progress file only if the tests pass.

**Others**
- Anthropic `code-review` (read): parallel reviewers, then a separate validator per finding.
- ruflo / claude-flow (reported): MCP server with a shared memory database; user reports of idle swarms and database locking.

**Patterns used in this design:** files and IDs as the interface; a script-owned append-only ledger; blindness by construction (fresh agents launched together that see only the artifact); a model named in every dispatch; resuming from recorded state.

## 3. Ledgers for agent research

**ResearchLedger** (read): `https://github.com/raja21068/ResearchLedger`, paper `https://arxiv.org/abs/2607.02520`.
- The public code is not the transactional ledger the paper describes. The package the paper names (`research/ledger`) is not in the repository.
- It has no actor, role or signature concept, and no transition table is enforced. Its `verified` status is not bound to a revision, candidate digest or frozen checker.
- Ideas taken from it: a hash-chained event log, an environment digest on each check, atomic writes.

**Others** (reported, source not read): `mareforma` (`https://github.com/mareforma/mareforma`), described as signing claims and linking them to a transparency log; `research-ledger-lite`; `scitex-clew`. None is reported to gate verification on an exact revision.

## 4. Search frameworks and solvers for Pilot B

**Evolutionary frameworks** (read from repositories and papers). All call a model on every mutation step, so none is a no-model baseline.

| Framework | Repository | Budget controls |
| --- | --- | --- |
| OpenEvolve | `https://github.com/algorithmicsuperintelligence/openevolve` | Iterations and evaluation timeout; no token cap |
| ShinkaEvolve | `https://github.com/SakanaAI/ShinkaEvolve` | Generations; a soft cost cap |
| CodeEvolve | `https://github.com/inter-co/science-codeevolve` | Epochs, timeouts, memory and CPU limits |
| ThetaEvolve | `https://github.com/ypwang61/ThetaEvolve` | Local models on GPUs |

No published covering-design result was found for any of them.

**Evaluator gaming.** Google's AlphaEvolve guide warns that it "may find inputs that cause the evaluator to return artificially high scores" (`https://docs.cloud.google.com/gemini/enterprise/docs/alphaevolve/developer-guide/reward-hacking-prevention`). Vesper (`https://arxiv.org/abs/2605.15221`) asserts that no existing framework detects this.

**No-model solvers for covering designs**
- PDO-COVER, a maintained fork of the Nurmela–Östergård simulated-annealing program: `https://github.com/germuth/Covering-PDO`.
- GPU weighted local search with tabu, MIT, reporting 23 new records: `https://github.com/hectorfarahani/covering-designs`.
- SAT with checked certificates, as in `https://arxiv.org/abs/2607.23766`.

## 5. Studies comparing single and multiple agents

| Study | What was counted | Lesson |
| --- | --- | --- |
| Tran and Kiela, `https://arxiv.org/abs/2604.02460` | Thinking tokens only, as a cap | Single agents matched or beat multi-agent systems. Caps were often unused, and prompts and answers were not counted. |
| Shen et al., `https://arxiv.org/abs/2603.29632` | Training time per candidate; model time and tokens excluded | One worktree per agent and a shared memory file. Token cost was unmatched and the coordinator used a stronger model. |
| Gusev and Bernal Neira, `https://arxiv.org/abs/2609.35719` | Rough subscription cost | A certificate checker accepted invalid steps: 269 certified bounds fell to 188 on recheck. Review was slower than production. |
| Zimmer et al., `https://arxiv.org/abs/2603.15914` | Nothing | Agents shrink evaluation sets, change several variables at once and stop early. |

For a comparison: count every token type for every agent from usage records; report what was spent, not the cap; give the arms the same model and starting state; run several seeds; re-verify claimed results with an independent verifier.

## 6. cyoda-go

From `cyoda help` 0.9.1 (read).

- Auth has two modes. Mock accepts every request. JWT requires a token for an M2M client; `cyoda token` signs the first admin token offline.
- There are no per-role permissions: a token with `ROLE_M2M` reaches every data operation of its tenant, including workflow import.
- A workflow is a state machine on an entity model. A transition fires when a client names it on a save, or automatically, or on a schedule. Criteria are evaluated first. A callout never writes the entity it runs for.
- Defaults: SQLite after `cyoda init`, REST on 8080, gRPC on 9090, admin on 9091, bound to 127.0.0.1.
- Releases install on Linux and macOS with `install.sh`, with `CYODA_VERSION` to pin and `CYODA_COSIGN_VERIFY=required` to require the signature. cyoda-go's own `release-smoke` workflow does this on `ubuntu-latest`.
