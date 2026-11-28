# Pilot B: find smaller covering designs

This pack tests whether coordination improves a search. Checking an answer is cheap and mechanical; finding one is hard. The acceptance rules referred to below are in [`docs/BRIEF.md`](../../docs/BRIEF.md), section 2. All scoring and decision rules are in section 6 of the brief.

Part 1 specifies the problem and the three tiers. Part 2 specifies the checker, which is written blind and frozen before any candidate exists.

# Part 1: The problem

## The problem in plain terms

Suppose you have 5 people and want to schedule meetings of 3 so that every pair of people is together in at least one meeting. Four meetings are enough: {1,2,3}, {1,4,5}, {2,4,5} and {3,4,5} contain all 10 pairs. Three are not enough, because each meeting holds 3 pairs and two meetings share at most one pair, so three meetings cover at most 9 of the 10 pairs. [1][s1]

That is a covering design. A (v, k, t) covering design is a collection of k-element blocks taken from v items such that every t-element subset lies inside at least one block. The covering number C(v, k, t) is the smallest number of blocks that can do this, so the example shows C(5, 3, 2) = 4. For most cells only two numbers are known: an upper bound U, the size of the best design found so far, and a lower bound L, a proven minimum. Known methods for improving U include greedy construction, simulated annealing, algebraic constructions using symmetry, and combining smaller designs. [1][s1]

## Search is hard, checking is easy

Take C(12, 6, 4), which a 2026 paper showed is exactly 41. There are 924 possible blocks of 6 out of 12, and roughly 4.75 × 10^71 ways to choose 41 distinct blocks, before using symmetry or other structure. Checking one proposal is tiny by comparison. Mark the 15 four-element subsets inside each of the 41 blocks, which is 615 marking operations, then confirm that all 495 four-element subsets of the 12 points were marked. The paper checks the 41-block design directly with two independently written programs, and rules out 40 blocks with machine-checked SAT certificates. [2][s2]

Checking a design establishes only an upper bound. Proving optimality takes a separate, much harder argument.

## Records and baseline

- **Live records:** the Covering Repository at coveringrepository.com. [3][s3] [4][s4]
- **Frozen archive:** the La Jolla Covering Repository, which accepts no changes after March 1, 2026, and is mirrored as a versioned Zenodo dataset. [5][s5] [6][s6]
- **Pinning:** at the freeze date, record the exact Zenodo version DOI and the date of the Covering Repository snapshot in `pack.toml`.

## Terms

| Term | Meaning here |
| --- | --- |
| Block | One k-element group in a design |
| Cell | One parameter set (v, k, t) together with its known bounds [4][s4] |
| Upper bound U | The size of the best design found so far for a cell |
| Lower bound L | A proven minimum for a cell |
| Starting design | The design an arm starts from and must improve |
| Locally irreducible | No single block can be removed without losing coverage |
| Size to beat | The starting design's size in tiers 1 and 2, or the snapshot record in tier 3 |

## Tier setup

**Smoke tier.** A few cells small enough to solve in seconds, such as (7, 3, 2) from a nine-block starting design. It is the example new users run first and the tier the conformance suite uses.

**Tier 1: calibration.** Three cells, each with a credible, locally irreducible starting design and a smaller verified design held in reserve. Validate both with the checker (B.8) and store the reserve where agents cannot read it. Budgets and setups are in the brief, section 5.

**Tier 2: benchmark comparison.**

- **Cells.** 24, chosen by a script with a fixed seed, stratified by v and by the gap between U and L. Cap them so that C(v, t) is at most 10^9 and the starting size times C(k, t) is at most 10^10, which keeps every check within the checker's limits.
- **Starting designs.** Both arms start each cell from the same locally irreducible design, larger than the snapshot record.
- **Solver baseline.** Run the standalone solver, which uses no model, on every cell under the same CPU cap. Do not drop cells it improves; the score already separates easy cells from hard ones.
- **Memorization risk.** A model may recall published record designs for small cells. Compare every result with the record design up to relabelling, and report matches.

**Tier 3: stretch, open records.** The record designs from the frozen snapshot are the starting designs. A design the checker accepts below the snapshot record is an improvement over the frozen baseline, and nothing more. Claiming a new public record needs a separate check of the live Covering Repository and the literature at the time of the claim. A listing that appears after the freeze date does not by itself show that the run rediscovered it.

## Allowed inputs

- **Tiers 1 and 2:** cell parameters, starting designs, a frozen bundle of key construction papers, standard libraries, and pinned SAT and ILP solvers. No record table and no record designs.
- **Tier 3:** the same, plus the frozen record table and record designs.
- **All tiers:** no network access beyond package registries.

## Competing routes

Natural routes for workers include local search from the starting design, constructions with an imposed symmetry group followed by ILP on orbits, combining smaller designs, and SAT or ILP with fixed partial structure. These give the coordinator real choices and give the failure ledger something to record.

## Negative controls

Before either arm runs, the checker must pass all fixtures, including four negative controls: a design missing exactly one t-subset (fixture B18), a block of size k − 1 (B04), a repeated element in a block (B06), and a relabelled copy of a design, which must not count as an improvement (B09).

# Part 2: The checker

**What it is.** A program that decides whether a proposed design is a valid covering and whether it beats the size to beat. It defines success in this pilot.

**Who writes it.** Under acceptance rule 3, two checker-author agents each write it from Part 2 alone, in a fresh context, without seeing candidate designs. The two versions are run against the fixtures and against generated designs, and any disagreement goes to the owner. The owner reviews one version with the checklist in B.7 and freezes it before any candidate exists. Its hash is recorded in `pack.toml`.

## B.1 Interface

`checker --cell v,k,t --record U --lower L --design PATH`

U is the size to beat. L is the lower bound from the frozen snapshot. PATH is the design file. The program prints one JSON object to standard output.

| Exit code | Verdict | Core verdict |
| --- | --- | --- |
| 0 | `improvement`: a valid covering with fewer than U blocks | accepted |
| 1 | `valid_not_improvement`: a valid covering with U or more blocks | unmet |
| 2 | `not_covering`: well formed, but some t-subset is not covered | rejected with counterexample |
| 3 | `malformed`: the file breaks the format rules | malformed |
| 4 | `below_lower_bound`: a valid covering with fewer than L blocks. This should be impossible. Stop the run and have the owner check the checker and the baseline. | alarm |
| 5 | Usage error, unreadable file or a size cap exceeded | error |

## B.2 Input format

- ASCII text. Lines end with `\n`, and the final `\n` is optional. A carriage return anywhere makes the file malformed.
- **Line 1** is the header `v k t`, which must match `--cell` exactly.
- **Every later line** is one block: exactly k distinct integers from 1 to v, in any order. Entries are separated by single spaces, with no leading or trailing spaces, no leading zeros and no signs.
- There must be at least one block. Blank lines are malformed.
- Repeated blocks are allowed, and each one counts toward the block total.
- The parameters satisfy 1 ≤ t ≤ k ≤ v.

## B.3 Checks, in order

Stop at the first failure.

1. **Carriage returns.** A carriage return anywhere in the file gives `malformed` with reason `format` at the first line that contains one.
2. **Header.** If it does not match the cell, the verdict is `malformed` with reason `header` at line 1.
3. **Blocks.** Check each block line from top to bottom. The first failure gives `malformed` with its line number and reason: `format` for anything other than single-space-separated plain integers, `size` for the wrong number of entries, `range` for an entry outside 1 to v, `repeated_element` for a repeated entry.
4. **Not empty.** A file with no block lines is `malformed` with reason `no_blocks` and line `null`.
5. **Coverage.** Every t-subset of {1, …, v} must lie inside at least one block. If one does not, the verdict is `not_covering`, and the output reports the uncovered t-subset that comes first in lexicographic order.
6. **Count.** Let b be the number of block lines. If b < L, the verdict is `below_lower_bound`. Otherwise, if b < U, it is `improvement`. Otherwise it is `valid_not_improvement`.

## B.4 Output

| Field | Value |
| --- | --- |
| verdict | One of the verdicts in B.1 |
| reason | For malformed: `header`, `format`, `size`, `range`, `repeated_element` or `no_blocks` |
| line | For malformed: the 1-based line number, or `null` for `no_blocks` |
| uncovered | For not_covering: the first uncovered t-subset as a sorted list |
| blocks | The number of block lines, when the file parsed |
| record, lower | U and L, echoed from the command line |
| design_sha256 | Hash of the design file |
| checker_version | Hash of the checker itself |

## B.5 Implementation notes

- **Size caps.** Exit with code 5 if C(v, t) is greater than 10^9 or if b × C(k, t) is greater than 10^10.
- **Suggested method.** Keep one bit for each t-subset, indexed by its rank in the combinatorial number system. Mark the t-subsets of every block, then scan for an unmarked bit. Memory is about C(v, t) / 8 bytes, or 125 MB at the cap.
- **Ordering trap.** The usual ranking orders subsets in colex order, not lexicographic order. If you scan by colex rank, the first unmarked bit is not necessarily the lexicographically first uncovered subset. Either rank in lexicographic order or find the minimum over all uncovered subsets.
- **Language.** At the caps, use a compiled language (C, C++, Rust or Go) or Python with NumPy. Plain Python is fine for small cells only. Use 64-bit integers for ranks.
- The program must be deterministic and use no network.

## B.6 Fixtures

The test cases are in [`fixtures/`](fixtures/), one folder per case, each with a `case.toml`, a design file and the expected output. Only the fields listed in each `expected.json` are compared, so hashes are not checked. Run them with:

```
uv run --project server arf-selftest packs/covering-designs -- path/to/checker
```

The 17 cases cover valid designs at and below the size to beat, the lexicographic ordering of uncovered subsets, a design missing exactly one subset, each malformed reason, header mismatch, relabelling, repeated blocks, block order, the t = 1 case, the lower-bound alarm and Windows line endings. During drafting the expected outputs were confirmed with a throwaway implementation, which is not part of this repository.

## B.7 Review checklist

- Every fixture passes.
- On the largest selected cell, the record design returns `valid_not_improvement`. Record the run time and set the time limit from it.
- Every record design and starting design for the selected cells returns `valid_not_improvement` against its own size.
- For each selected cell, removing one block from the record design should return `not_covering`. A valid result would itself be an improvement, so have the owner look at it. Confirm these verdicts with an independent implementation such as Sage's covering-design module. [7][s7]
- Before reading the code, the reviewer writes three test cases of their own, and they pass.
- The uncovered subset reported is the lexicographically first one. Fixture B03 checks this.

## B.8 Validating starting and reserve designs

- **Starting design.** With U set to its own size, the checker must return `valid_not_improvement`.
- **Locally irreducible.** For each block in turn, the checker must return `not_covering` for the design without that block.
- **Reserve design (tier 1).** With U set to the starting design's size, the checker must return `improvement`.

## Sources

1. [Covering design (Wikipedia)][s1]
2. [The covering number C(12, 6, 4) is 41][s2]
3. [Covering Repository][s3]
4. [Links of minimum degree and exact covering numbers][s4]: describes the frozen repository, its successor and current open cells.
5. [The La Jolla Combinatorics Repository][s5]: Gordon's retirement notice.
6. [La Jolla Coverings Repository on Zenodo, version 1.2][s6]
7. [Sage covering-design module][s7]

[s1]: https://en.wikipedia.org/wiki/Covering_design
[s2]: https://arxiv.org/abs/2607.23766
[s3]: https://coveringrepository.com/
[s4]: https://arxiv.org/abs/2610.31696
[s5]: https://dmgordo.github.io
[s6]: https://zenodo.org/records/19735294
[s7]: https://doc.sagemath.org/html/en/reference/combinat/sage/combinat/designs/covering_design.html
