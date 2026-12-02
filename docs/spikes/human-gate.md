# Spike: a human click the model cannot bypass

## Question

Can an MCP tool be marked so that Claude Code asks the person on every call, in every permission mode, and refuses the call when no person is present?

## Method

The throwaway plugin's MCP server (official Python SDK 1.15.0) exposes:

- `gated`, whose tool definition carries `_meta` `{"anthropic/requiresUserInteraction": true}`. With the low-level server this is `types.Tool(name=..., inputSchema=..., **{"_meta": {...}})`;
- `elicit`, which calls `session.elicit(...)` with a one-boolean schema and returns the outcome.

Each was called headless with `claude -p` (Claude Code 2.1.332) under the settings below, and `gated` was then called from interactive sessions with a person answering. The server logs every call it receives, so "refused" means the tool never ran.

## Result

**Headless, the flag is honoured in every configuration tried.** The call is denied with `MCPTool requires permission.`, it is listed under `permission_denials`, and the server never receives it.

| `claude -p` configuration | `gated` |
| --- | --- |
| default mode | Denied |
| `--permission-mode bypassPermissions` | Denied |
| `--dangerously-skip-permissions` | Denied |
| `--allowedTools mcp__plugin_arfprobe_echo__gated`, default mode | Denied |
| the same allow rule with `bypassPermissions` | Denied |
| a `PreToolUse` hook returning `permissionDecision: "allow"`, default and bypass modes | Denied |

An allow rule, bypass mode and an approving hook are the three ways a model or a configuration could otherwise skip a prompt. None of them runs the tool.

**Elicitation is weaker as a gate.** In default mode the `elicit` tool is denied like any tool without an allow rule. In `bypassPermissions` mode the tool runs, and the elicitation returns `{"action": "cancel"}` because nobody is there to answer. The tool body executes before the person is asked, so a gate built on elicitation depends on the server treating everything but an explicit acceptance as a refusal.

**Interactive, a prompt appears in every mode tried, and the person's answer decides.** Each session was started with `claude --plugin-dir <probe plugin>` and asked to call `gated`. The session transcripts record the permission mode and the tool result.

| Session mode | Prompt | Outcome |
| --- | --- | --- |
| `auto` | Appears, offering "Yes" and "No" only | "Yes" runs the tool once (`CONFIRMED`) |
| `auto`, a later call | Appears again | "No" stops the call: the tool result is a rejection and the server never receives the call |
| `bypassPermissions` | Still appears | "Yes" runs the tool (`CONFIRMED`) |
| `bypassPermissions`, prompt left unanswered | Stays on screen | After two minutes the call was still pending and the server had received nothing. "No" then stops it: the tool result is a rejection |

After a "No", the session reports that the call did not run and stops to wait for the person's next instruction. The prompt offers no "always allow" choice, so an approval covers one call and cannot be made to cover later ones. The owner's configured mode is `auto`, so `default` mode was not observed interactively; it is stricter than `auto`, and headless it denies the call.

## Consequences for the design

- The human-owner tools carry `"anthropic/requiresUserInteraction": true`. The conformance suite's case "`accept_result` with no person present is denied" is met by the flag alone.
- The elicitation fallback and the one-time-code fallback are not selected. The design's primary mechanism stands as written: Claude Code prompts the person on every call of a flagged tool, in bypass mode too, the call waits for the answer, and no allow rule, permission mode or approving hook runs the tool without it.
- The prompt is Claude Code's, so it protects only calls that come through Claude Code. The server therefore accepts calls from the session process alone; see [`process-identity.md`](process-identity.md).
