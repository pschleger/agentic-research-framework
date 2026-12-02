# Spike: hook-stamped identity on MCP tool calls

## Question

Can a plugin `PreToolUse` hook set a field on an MCP tool's input, from identity that Claude Code supplies and the model cannot choose, so that the ledger server learns each caller's true role?

## Method

A throwaway plugin `arfprobe`, loaded with `claude --plugin-dir` (Claude Code 2.1.332), holding:

- a stdio MCP server (official Python SDK 1.15.0, low-level `Server`) with a tool `echo` that returns and logs its raw arguments;
- a `PreToolUse` hook matching the tool, which logs its whole payload and returns `hookSpecificOutput.updatedInput` with `_actor` set from the payload's `agent_id` and `agent_type`;
- a plugin agent `probe` whose `tools` lists only the echo tool.

One headless session (`claude -p`, `bypassPermissions`) called the tool twice from the main session and from two `probe` subagents, in each place once plainly and once with a model-supplied `_actor`. The server's own log, not the model's report, is the evidence.

## Result

The identity stamp works as designed. The token fallback is not needed.

| Observation | Result |
| --- | --- |
| `agent_id` and `agent_type` in the hook payload for a plugin subagent | Present: `agent_id` such as `af97c336ec80bf711`, unique per subagent |
| The same for the main session | Both keys are absent from the payload |
| `agent_type` of a plugin agent | `arfprobe:probe`: the plugin name, a colon, the agent name |
| `updatedInput` reaches the MCP server | Yes: the server received `_actor` exactly as the hook wrote it |
| A model-supplied `_actor` | Overwritten, in the main session and in a subagent. The hook saw the forged value in `tool_input`; the server never did |
| The plugin agent's `tools` restriction | Held: the subagent had only `mcp__plugin_arfprobe_echo__echo`, and no Bash or Read |
| Tool name seen by hooks | `mcp__plugin_<plugin>_<server>__<tool>`; the payload also carries `mcp_server` |
| Hooks in `bypassPermissions` mode | Run, and the payload carries `permission_mode` |

Other payload keys: `session_id`, `transcript_path`, `cwd`, `tool_use_id`, `prompt_id`, `effort`, `hook_event_name`.

**`updatedInput` and permission.** `updatedInput` is applied whether or not the hook also returns a permission decision. A hook that returns `permissionDecision: "allow"` approves the call without a prompt in default mode. A hook that returns only `updatedInput` leaves the normal permission flow in place.

## Consequences for the design

- Claude Code supplies each caller's identity to hooks, and the model cannot choose it. The design uses that identity, delivered by an HTTP hook report instead of a field written into the tool input; see [`process-identity.md`](process-identity.md). The `SubagentStart` token fallback is not used.
- **Role mapping uses the namespaced type.** The server maps `arf:worker`, `arf:referee` and `arf:checker-author` to roles, treats a payload with neither key as the main session, and refuses everything else. A project agent that happens to be named `worker`, or a built-in agent such as `general-purpose`, has a different `agent_type` and is refused.
- **`agent_id` is the Actor ID.** It is unique per subagent, which is what claiming an attempt or a review slot needs.
- **Rewriting tool input is possible, and that is a risk as well as a tool.** Any hook the session loads can change a call's arguments, including one an agent adds to the project's settings. The design does not rely on tool input to say who is calling.
- Plugin agents' `tools` restrictions hold, so a role's agent has only the tools its definition lists.
