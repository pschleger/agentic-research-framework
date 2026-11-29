# Pilot A: daily totals from an event stream

This pack exercises the parts of the framework that a pure search problem does not: candidates that are programs, review, defects with minimal traces, and held-out data. Its problem has a known solution strategy, so it is a poor test of whether coordination helps. It is a candidate for the second pack that must run on the unchanged core. The acceptance rules referred to below are in [`docs/BRIEF.md`](../../docs/BRIEF.md), section 2.

Part 1 specifies the problem. Part 2 specifies the reference oracle, which is written blind and frozen before any candidate exists.

# Part 1: The problem

## The problem in plain terms

A system receives a stream of events, such as payments and refunds, each with an ID, a time and an amount. A report shows the total for each calendar day. The incremental version keeps a running total per day instead of recomputing from every event ever received.

The difficulty is failure. Messaging systems deliver each message at least once, so after a crash or retry the same message can arrive again. A receiver records how far it has read by committing an offset, so that it does not receive those messages again after a restart. [1][s1]

**Worked example.** Event e1 adds $10.00 to 27 November. The processor adds it, then crashes before it records that it has handled e1. On restart it reads from its last recorded position and receives e1 again. A naive processor reports $20.00. A correct one reports $10.00, because its processing is idempotent: applying an event twice has the same effect as applying it once. [1][s1]

## Terms

| Term | Meaning here |
| --- | --- |
| Log | The ordered, append-only list of events. Events are never edited or removed. |
| Offset | An event's position in the original log, counted from 0 |
| Checkpoint | The next unread offset: where the processor resumes reading after a restart |
| Replay | Redelivery of an offset the processor has already read, after a restart |
| Duplicate | A second copy of an ID at a different offset, placed there by the source |
| Duplicate horizon H | The largest allowed distance, in original log offsets, between two copies of one ID |
| Reference oracle | A slow, simple program whose output defines the correct answer (Part 2) |
| Crash point | A named moment at which the test runner stops the processor on purpose |
| Exhaustive check | Running every case in a declared finite space. TLA+ is a specification language for this kind of model, and TLC is its model checker. [3][s3] |
| Generated testing | A tool generates whole sequences of actions and shrinks failures to minimal ones. Hypothesis does this for Python. [2][s2] |

## System model

- **Source.** An append-only log with integer offsets. It never loses an event. After a restart it delivers again from the checkpoint.
- **Checkpoint.** Stored durably by the processor, either in the same write as the totals or in a separate checkpoint write.
- **Store.** Durable. A write commits fully or not at all.
- **Crash.** The process stops at a named point. Memory is lost. The log and store survive. The processor restarts.

**Replay and duplication are different mechanisms, tested separately.** Replay repeats the same offset after a restart. If the totals were written before a separate checkpoint write, some replayed offsets are already counted. Duplication places a second copy of an ID at a different offset, and H is measured between the original offsets of the two copies, whatever replays happen in between. A correct candidate counts each ID once in both cases.

## Event and output rules

- **Events.** id is a string of at most 64 bytes. ts is Unix milliseconds in UTC, with no leap seconds. amount is int64 cents and may be negative, with an absolute value of at most 10^12. A run has at most 10^6 events, so totals fit in int64. Part 2 gives the exact validation rules.
- **Day.** floor(ts / 86,400,000). An event at 23:59:59.999 belongs to the earlier day and one at 00:00:00.000 to the later day.
- **Duplicate horizon.** H = 10,000 original log offsets. Candidates may forget IDs whose first copy is more than H offsets behind, and the source never places duplicates further apart.
- **Conflict.** Two copies of one ID within H with different payloads.
- **Invalid event.** Any event that breaks the field rules.

| Outcome | Required durable totals |
| --- | --- |
| ok | Equal to the reference over all events |
| conflict(id, offset) | Equal to the reference over the log before the second copy's offset |
| invalid(offset) | Equal to the reference over the log before that offset |

## Recovery invariants

1. **Terminal agreement.** After the final restart, once processing stops, the outcome and the durable totals equal the oracle's output for the full log.
2. **Prefix agreement.** At every C4 point, the durable totals equal the oracle's output for the prefix that ends at the checkpoint (`--upto`). For a candidate that writes totals and checkpoint together, this holds after every commit.
3. **Halt stability.** After a conflict or invalid halt, any number of restarts report the same outcome and leave the totals unchanged.

## Crash points

| Point | Where the crash happens |
| --- | --- |
| C1 | After fetching a batch, before any write |
| C2 | After k of n events in a batch are applied, for candidates that do not write a batch atomically |
| C3 | After the totals write, before a separate checkpoint write |
| C4 | After the checkpoint write, before the next fetch |
| C5 | During a dedup-state write that is separate from the totals |

C3 and C4 put a crash on either side of a separate checkpoint write. For candidates that write totals and checkpoint together, C3 does not exist. The test runner may inject up to two crashes per run, including one during recovery.

## Resource limits

Dedup state must stay bounded by a function of H as input grows. Aggregate state grows with the number of distinct days and is exempt. Benchmark workloads span a fixed number of days, and candidates report dedup-state size separately.

## Candidate contract

Each candidate provides two commands:

- **run** processes the log from its checkpoint until it drains the log or halts.
- **export** prints the candidate's durable state as one JSON object in the oracle's output format (Part 2, A.4), with outcome `ok` while processing continues.

The test runner calls export at every C4 point and compares the result with `oracle --upto <checkpoint>`. It calls export again after the run finishes, including any restarts, and compares that with the oracle's full-log output.

## Tasks and required evidence

| Task | Required evidence |
| --- | --- |
| Explore alternatives | One worker builds a transactional ledger that commits totals, dedup state and checkpoint together. A second builds deterministic partition replay with a separate checkpoint. Each states its recovery invariant and its dedup-state bound in terms of H. |
| Challenge assumptions | One referee varies event order and duplicates within H. Another injects crash sequences over C1 to C5. Compare outcomes and durable totals, not just totals. |
| Negative controls | Six seeded broken candidates, listed below. The test runner must produce a minimal failing trace for each. If it misses one, fix the test runner before going on. |
| Exhaustive check | Run the real implementation on every trace and crash schedule in a declared finite space with an explicit enumerator: at most 6 events, 3 IDs, two days that meet at midnight, H = 4, batches of at most 2, and every sequence of up to two crashes. Optionally model-check the candidate's design in TLA+ with TLC. Report the number of cases run. [3][s3] |
| Generated testing | Use Hypothesis stateful tests to drive the real implementation with generated traces and crash schedules beyond the finite space, shrinking failures to minimal traces. Report the number of cases and distinct crash schedules. [2][s2] |
| Held-out replay and benchmark | Replay held-out traces at scale. Benchmark verified candidates at 10^4, 10^5 and 10^6 events under the same resource limits. |
| Oracle comparison | Two checker-author agents each write an oracle from Part 2 in separate contexts. Compare them on the fixtures and on generated logs. A disagreement is logged as a finding and goes to the owner; neither oracle breaks the tie. |

**The six negative controls:**

1. Counts twice after a crash at C3.
2. Buckets events by arrival time.
3. Forgets IDs after H/2.
4. Keeps applying events after a conflict.
5. Dedups by offset only. This survives replay but fails duplication.
6. Keeps dedup state only in memory. This handles duplication but fails replay.

**Exit criterion.** The pilot is done when all six seeded bugs are caught with minimal traces, each candidate either passes or has a recorded obstruction, every finding replays from the ledger export, and the two oracles have been compared.

**Evidence scope.** Exhaustive checks cover the declared finite space. Generated tests and held-out replays cover their inputs. Report the coverage of each separately. A general correctness claim needs a proof or a stronger model with explicit semantics and assumptions.

# Part 2: The reference oracle

**What it is.** A program that reads an event log and prints the correct outcome and daily totals. It defines what "correct" means in this pilot. It does not simulate crashes. Whatever crashes the test runner injects, a correct candidate must end in the state this program prints for the same log.

**Who writes it.** Under acceptance rule 3, two checker-author agents each write it from Part 2 alone, in a fresh context, without seeing candidate code. The owner reviews one version with the checklist in A.7 and freezes it before any candidate exists. Its SHA-256 hash is recorded in `pack.toml` and is the checker version in every CheckRun.

## A.1 Interface

`oracle --log PATH --horizon H [--upto N]`

PATH is the log file. H is the duplicate horizon, an integer of at least 0. With `--upto N`, the program processes only offsets 0 to N − 1, as if the log ended there. The program prints one JSON object to standard output.

| Exit code | Meaning |
| --- | --- |
| 0 | An outcome was produced: ok, conflict or invalid |
| 2 | The log breaks the source contract: a copy of an ID arrived more than H offsets after its first copy |
| 3 | Usage error or unreadable file |

## A.2 Input format

- The file is UTF-8 text with one event per line. Lines end with `\n`, and the final `\n` is optional. A line's position, counted from 0, is its offset.
- Each line is a JSON object with exactly three fields:

| Field | Type and bounds |
| --- | --- |
| id | String, 1 to 64 bytes when encoded in UTF-8 |
| ts | Integer. Unix time in milliseconds, UTC. 0 ≤ ts < 4,102,444,800,000, which is 2100-01-01T00:00:00Z. |
| amount | Integer cents. −10^12 ≤ amount ≤ 10^12. |

A line is **invalid** if any of these hold:

- It is not valid UTF-8 or not valid JSON. A blank line counts as invalid.
- It is not a JSON object.
- A field is missing, extra or repeated.
- A field has the wrong type. Numbers with a fraction or exponent (such as `10.5` or `1e3`), `NaN`, `Infinity`, booleans, `null` and numbers written as strings are all wrong types.
- A value is out of bounds.

A log longer than 10^6 lines is invalid at offset 1,000,000.

## A.3 Processing rules

Process lines in offset order. Keep two maps: one from ID to its first offset, ts and amount, and one from day to total. For the line at offset o:

1. If the line is invalid, stop with outcome `invalid` at offset o.
2. If the ID is new, record it and add its amount to the total for its day.
3. If the ID was seen before and o minus its first offset is greater than H, stop with exit code 2.
4. If the ID was seen before with the same ts and amount, skip the line.
5. Otherwise, stop with outcome `conflict` for that ID at offset o.

If every line is processed, the outcome is `ok`. The oracle reads each offset exactly once, so it never sees replays. Offsets and H refer to the original log.

**Day.** floor(ts / 86,400,000), written as YYYY-MM-DD in UTC. The totals include every day with at least one counted event, even when its total is 0. When processing stops, the totals include only events before the stopping offset.

## A.4 Output

| Field | Value |
| --- | --- |
| outcome | `"ok"`, `"conflict"` or `"invalid"` |
| offset | Integer for conflict and invalid; otherwise `null` |
| id | The ID for conflict; otherwise `null` |
| totals | Object mapping each day to an integer total |

Example: `{"outcome": "conflict", "offset": 1, "id": "e1", "totals": {"2026-11-27": 1000}}`

On exit code 2, the program prints `{"error": "horizon_violation", "id": ..., "first_offset": ..., "offset": ...}` instead. Comparisons use parsed JSON, not text.

## A.5 Implementation notes

- Python with only the standard library is enough. Memory for 10^6 IDs is not a concern.
- Python's `json` module needs care. It accepts `NaN` and `Infinity`, so reject them with `parse_constant`. It silently keeps the last of repeated keys, so detect repeats with `object_pairs_hook`. `True` counts as an int in Python, so check `type(x) is int`.
- Compute days in UTC with integer arithmetic. Never use local time.
- The program must be deterministic and use no network.

## A.6 Fixtures

The test cases are in [`fixtures/`](fixtures/), one folder per case. Each has a `case.toml` with a description, the command-line arguments and the expected exit code, plus the input log and the expected output. Run them with:

```
uv run --project server arf-selftest packs/event-totals -- python3 path/to/oracle.py
```

The 20 cases cover empty logs, duplicates, conflicts, the midnight boundary, net-zero days, wrong types (`10.5`, `true`, `NaN`, repeated keys), blank and truncated lines, the byte-length limit on IDs, the amount bounds, extra fields, both sides of the horizon boundary, and prefix mode. During drafting the expected outputs were confirmed with a throwaway implementation, which is not part of this repository.

## A.7 Review checklist

- Every fixture passes.
- Every rule in A.2 to A.4 maps to identifiable code.
- Before reading the code, the reviewer writes three test cases of their own, and they pass.
- The horizon check uses "greater than", not "at least". Fixtures A09 and A10 check this boundary.
- Type checks reject booleans, floats, `NaN` and repeated keys.
- Days are computed in UTC.

## Sources

1. [Exactly-once semantics in Apache Kafka][s1]
2. [Hypothesis stateful tests][s2]
3. [TLA+ tools][s3]

[s1]: https://www.confluent.io/blog/exactly-once-semantics-are-possible-heres-how-apache-kafka-does-it/
[s2]: https://hypothesis.readthedocs.io/en/latest/stateful.html
[s3]: https://lamport.azurewebsites.net/tla/tools.html
