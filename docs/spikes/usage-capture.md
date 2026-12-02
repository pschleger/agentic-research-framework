# Spike: per-agent token usage

## Question

Can the plugin read each agent's token usage, by type, and its wall-clock time, without an API key or a telemetry pipeline?

## Method

The throwaway plugin registers `SubagentStart`, `SubagentStop` and `Stop` hooks that log their payloads. One headless session (Claude Code 2.1.332) launched two subagents. Usage was then read from the transcript files and compared with the totals Claude Code itself reports in the `--output-format json` result.

## Result

Transcripts carry per-message usage, and summing it reproduces Claude Code's own totals exactly. The OpenTelemetry fallback is not needed.

### Hook payloads

| Hook | Keys beyond `session_id`, `transcript_path`, `cwd`, `hook_event_name`, `prompt_id` |
| --- | --- |
| `SubagentStart` | `agent_id`, `agent_type` |
| `SubagentStop` | `agent_id`, `agent_type`, `agent_transcript_path`, `last_assistant_message`, `permission_mode`, `effort`, `stop_hook_active` |
| `Stop` (main session) | `last_assistant_message`, `permission_mode`, `effort`, `stop_hook_active` |

`transcript_path` is always the main session's transcript. `agent_transcript_path` is `<project dir>/<session id>/subagents/agent-<agent_id>.jsonl`. Beside it, `agent-<agent_id>.meta.json` holds `agentType`, `model`, `toolUseId` and `spawnDepth`.

### Transcript schema

Each line is one JSON record with a `type`. Usage is on records with `type == "assistant"`:

| Field | Meaning |
| --- | --- |
| `message.id` | The API message ID |
| `message.model` | The model that answered |
| `message.usage.input_tokens` | Uncached input tokens |
| `message.usage.cache_read_input_tokens` | Input tokens read from cache |
| `message.usage.cache_creation_input_tokens` | Input tokens written to cache |
| `message.usage.output_tokens` | Output tokens |
| `requestId` | The API request ID |
| `timestamp` | ISO 8601 time of the record |
| `agentId` | Present on subagent records only |

**Repeated message IDs.** One API message is written as one record per content block (for example a `thinking` record and a `text` record, or two `tool_use` records), each repeating the same `message.id` and the same full `usage`. Summing every record double-counts. The correct total takes one usage per distinct `message.id`.

**Check.** Deduplicated by `message.id`, the main transcript sums to input 8, cache read 110,725, cache creation 23,757, output 1,311, which equals the `usage` block of the session's JSON result field for field. Adding the two subagent transcripts (output 416 and 736, cache read 1,986 and 2,091) gives output 2,463 and cache read 114,802, which equals the result's `modelUsage` totals for the whole session.

**Wall-clock time.** The difference between the first and last `timestamp` in an agent's transcript: 4.2 s and 6.4 s for the two subagents here.

**The main session's own usage** is in the main transcript at `transcript_path`, in the same schema, with no `agentId`. It excludes subagents, whose usage is only in their own files.

## Consequences for the design

- Section 8 of the design stands. `SubagentStop` reports `agent_id`, `agent_type` and `agent_transcript_path` to the server, which reads the transcript, sums usage per distinct `message.id`, and takes the elapsed time from the timestamps. This maps directly onto `record_usage(run_id, agent_id, role, tokens, wall_clock_s, attempt_id)`.
- The four token types stored are `input`, `cache_read`, `cache_creation` and `output`.
- The coordinator's usage is read from the main transcript when `Stop` reports. The transcript grows across turns, so the server records the delta since its previous reading, keyed by `message.id`.
- The attempt an agent served is not in any hook payload. The server links usage to an attempt through the claim: the `agent_id` that called `my_brief` or `my_assignment`.
- Transcripts are written inside the session's reach, so an agent could alter one. Usage is information for the owner and for Pilot B's comparison, and nothing in the acceptance rules depends on it.
- The transcript format is not a documented interface. The server's parser is covered by a conformance test with a sample transcript, so a format change shows up as a failing test.
