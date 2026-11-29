"""Token usage and wall-clock time read from Claude Code transcript files."""
import json
from datetime import datetime
from pathlib import Path

_FIELDS = {
    "input": "input_tokens",
    "cache_read": "cache_read_input_tokens",
    "cache_creation": "cache_creation_input_tokens",
    "output": "output_tokens",
}


def _parse_time(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def read_usage(transcript: Path, seen: set[str]) -> tuple[dict[str, int], float, set[str]]:
    """Sum usage over `assistant` records once per `message.id` not in `seen`.

    Returns the token totals, the seconds between the first and last timestamp
    among the newly counted records (0.0 for fewer than two), and the new IDs.
    A line that is not a complete JSON record is skipped.
    """
    tokens = dict.fromkeys(_FIELDS, 0)
    new_ids: set[str] = set()
    times: list[datetime] = []
    with open(transcript, "rb") as f:
        for line in f:
            try:
                record = json.loads(line.decode("utf-8"))
                if record.get("type") != "assistant":
                    continue
                message = record["message"]
                message_id = message["id"]
                usage = message["usage"]
                stamp = _parse_time(record["timestamp"]) if "timestamp" in record else None
                counts = {k: int(usage.get(v, 0)) for k, v in _FIELDS.items()}
            except (ValueError, KeyError, TypeError, AttributeError):
                continue
            if message_id in seen or message_id in new_ids:
                continue
            new_ids.add(message_id)
            for key, n in counts.items():
                tokens[key] += n
            if stamp is not None:
                times.append(stamp)
    seconds = (max(times) - min(times)).total_seconds() if len(times) > 1 else 0.0
    return tokens, seconds, new_ids


def record_transcript(service, run_id: str, transcript: str, agent_id: str, role: str,
                      attempt_id: str | None) -> None:
    """Record for the run, through `service`, the usage in `transcript` that
    no Usage record counts yet. The IDs of the messages counted are kept on
    the record, so a transcript read again, in this process or another,
    adds only what it has gained. Raise OSError or ValueError if the
    transcript cannot be read."""
    tokens, seconds, new = read_usage(Path(transcript), service.counted_messages(transcript))
    if new:
        service.record_usage(run_id, agent_id, role, tokens, seconds, attempt_id,
                             message_ids=sorted(new), transcript=transcript)
