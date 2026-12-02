# Spike: identifying the session by its process

## Question

The ledger server runs outside the session and listens on localhost, so an agent's shell command can reach it directly. A shared secret cannot tell genuine calls from forged ones, because agents can read whatever the session can read. Can the server instead tell which process a call comes from, and learn which agent is calling, without any secret?

## Method

A throwaway plugin `arfhttp` (Claude Code 2.1.332) with:

- an MCP server reached over HTTP on `127.0.0.1` (`.mcp.json` entry of type `http`), built with the official Python SDK 1.15.0, exposing a tool `whoami`;
- `PreToolUse` and `SubagentStart` hooks of type `http`, posting to an endpoint on the same server;
- a plugin agent `probe` with the `whoami` tool and Bash.

For every request the server looked up the process that owned the client end of the connection (`lsof -nP -iTCP:<client port> -FpcR`, then `proc_pidpath`) and logged it with the request. One headless session called `whoami` from the main session and from a `probe` subagent, and each of them also ran `curl` from its shell to post a forged hook report. The session's process ID was recorded when it was launched.

## Result

| Request | Process at the other end |
| --- | --- |
| `whoami` from the main session | pid 51294: the Claude Code binary, the session itself |
| `whoami` from the subagent | pid 51294: the same process |
| `PreToolUse` and `SubagentStart` hook reports | pid 51294 |
| `curl` run by the main session's shell | pid 51398: `/usr/bin/curl` |
| `curl` run by the subagent's shell | pid 51427: `/usr/bin/curl` |

1. **The session is one identifiable process.** MCP calls and hook reports all come from the session process, whether the main session or a subagent made the call. Anything an agent runs from a shell is a different process.
2. **HTTP hooks work and carry identity.** A hook of type `http` posts Claude Code's hook payload as JSON. For a subagent's call it carries `agent_id` and `agent_type` (`arfhttp:probe`); for the main session both are absent. `SubagentStart` reports the same pair.
3. **A report and its call share an ID.** The `PreToolUse` payload's `tool_use_id` equals the `claudecode/toolUseId` that the MCP `tools/call` request carries in `_meta`. The report arrives before the call.

The forged reports were distinguishable on the first point alone: they came from `curl`, not from the session.

**Scope.** The spike server ran inside the same sandbox as the session. Process IDs are the same inside and outside a sandbox, and a server outside has fuller access to process information, not less. Inside the sandbox `ps` is not permitted, while `lsof` and `proc_pidpath` are.

## Consequences for the design

- The server accepts MCP calls and hook reports only from the session process, and takes the caller's identity from Claude Code's own hook report, joined to the call by its ID. There is no shared secret and no field in the tool input that says who is calling.
- A call whose report has not arrived is not acted on. An agent that disables or redirects the plugin's hooks therefore locks the session out.
- The server needs to know which process is the session. The launcher that starts the session tells it, over a channel that agents in a sandboxed session cannot reach.
- A second Claude started by an agent is a different process from the registered session, so it is refused even though it is a genuine Claude Code binary.
- Hooks are declarations in `hooks.json`. The plugin ships no hook scripts.
