# Spike: a human click the model cannot bypass

## Question

Can an MCP tool be marked so that Claude Code asks the person on every call, in every permission mode, and refuses the call when no person is present?

## Method

The throwaway plugin's MCP server (official Python SDK 1.15.0) exposes:

- `gated`, whose tool definition carries `_meta` `{"anthropic/requiresUserInteraction": true}`. With the low-level server this is `types.Tool(name=..., inputSchema=..., **{"_meta": {...}})`;
- `elicit`, which calls `session.elicit(...)` with a one-boolean schema and returns the outcome.

Each was called headless with `claude -p` (Claude Code 2.1.332) under the settings below. The server logs every call it receives, so "refused" means the tool never ran.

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

**Not yet observed: the interactive prompt.** Two checks need a person at the keyboard and are outstanding:

1. In an interactive session in default mode, calling `gated` shows a prompt, and approving it runs the tool.
2. The same in an interactive session started with `--permission-mode bypassPermissions`: a prompt still appears.

To run them, from a scratch directory: `claude --plugin-dir <path to the probe plugin>` (then again with `--permission-mode bypassPermissions`), ask for the `gated` tool to be called, and note whether a prompt appears and whether the reply contains `CONFIRMED`. Also choose "always allow" if the prompt offers it, call the tool again, and note whether it prompts again.

## Consequences for the design

- The human-owner tools carry `"anthropic/requiresUserInteraction": true`. The conformance suite's case "`accept_result` with no person present is denied" is met by the flag alone.
- The elicitation fallback and the one-time-code fallback are not selected. If the two interactive checks show a prompt in both modes, the design's primary mechanism stands as written. If the prompt does not appear in bypass mode, or "always allow" silences later prompts, the one-time-code fallback applies to that case.
- The stamp hook does not return `allow` for owner tools (see [`hook-identity.md`](hook-identity.md)), so the gate does not rest on the flag alone.
