# Desk pack

The claim is a text file holding one integer `v`, optionally followed by one newline. A unit supplies the integer `n` to beat.

`checker.py --n N --candidate PATH` prints one JSON object and exits with:

| Exit | Output | When |
| --- | --- | --- |
| 0 | `{"verdict": "better", "score": v}` | `0 <= v < N` |
| 1 | `{"verdict": "valid", "score": v}` | `v >= N` |
| 2 | `{"verdict": "wrong", "counterexample": v}` | `v` is negative |
| 3 | `{"verdict": "malformed"}` | the file does not hold one integer |
