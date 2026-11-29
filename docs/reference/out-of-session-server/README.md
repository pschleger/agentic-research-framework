# Reference: the out-of-session server

This branch holds the framework as built around a ledger server that runs outside the Claude Code session, with the session identified by its operating-system process. It is kept for reference. The design it implements is `docs/superpowers/specs/2026-11-28-plugin-core-design.md` as it stands on this branch, and the plan is `docs/superpowers/plans/2026-11-29-plugin-runtime.md`.

## What is here

- `server/arf/`: the ledger and its rules, pack manifests and registered pack copies, the verifier, an execution sandbox (Seatbelt and bubblewrap), session identity by process, hook reports over HTTP, the MCP tools and HTTP application, the server process with its control channel, the `arf` launcher and setup, the Cyoda store with large content chunked into edge messages, and the plugin under `server/arf/plugin/`.
- `docs/USING.md`: the user guide for this version.
- CI passes on Linux and macOS at commit `675fdc8`: 818 tests, with both sandboxes, the Linux process-identity code and Cyoda exercised.

## State when it was set aside

- Tasks 1 to 13 of the plan and a whole-branch review with two fix passes are complete.
- Task 14, the owner's first real session, found that the owner's approval prompt does not appear in an interactive session in bypass-permissions mode over the HTTP MCP connection, although a headless session denies the call. The cause is not established. The findings from that session are at the end of `build-ledger.md`.
- The owner judged this version to carry too much ceremony for a research tool whose results are reviewed independently, and the design moved to a service that runs inside the session.

## The files in this folder

- `build-ledger.md`: the running record of the build: every ruling made during it, every finding deferred, and the findings from the owner's first session.
- `final-review-findings.md`: the findings of the whole-branch review, with the ruling on each.
- `final-fix-report.md`: what the fix passes changed, finding by finding.
