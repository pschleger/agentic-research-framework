# Toy pack

The claim is a text file holding one integer `n`, optionally followed by one newline.

`checker.py --beat N --floor F --candidate PATH` prints one JSON object and exits with:

| Exit | Output | When |
| --- | --- | --- |
| 0 | `{"verdict": "better", "score": n}` | `F <= n < N` |
| 1 | `{"verdict": "valid", "score": n}` | `n >= N` |
| 2 | `{"verdict": "wrong", "counterexample": n}` | `n` is negative |
| 3 | `{"verdict": "malformed"}` | the file does not hold one integer |
| 4 | `{"verdict": "alarm"}` | `0 <= n < F` |
