"""A run's figures from the ledger's records: the best verified result per
instance, the score over them, how much of the tier they cover, and the
usage. The ledger service and the browser UI both compute them here."""
from __future__ import annotations

from typing import Any, Iterable

from . import units
from .ledger import guards
from .pack import Pack, aggregate


def best(view, run: dict[str, Any], pack: Pack) -> dict[str, dict]:
    """The best verified score per instance on the run's scoring target."""
    return guards.best_verified(view, run, pack.better == "lower")


def score(pack: Pack, best: dict[str, dict]) -> float | None:
    """The pack's aggregate over the best score per instance; None when no
    instance has one."""
    scores = [held["score"] for held in best.values()]
    if not scores:
        return None
    return aggregate(pack.aggregate, scores)


def coverage(view, pack: Pack, run: dict[str, Any], best: dict[str, dict]) -> dict[str, int]:
    """How much of the run's tier a score covers: the instances with a
    verified result, and the instances of the run (for a tier that names a
    source, the units the run took)."""
    return {"covered": len(best), "instances": len(units.instances(view, pack, run))}


def usage(view, run_id: str) -> dict:
    """Tokens by role and type, and wall-clock seconds by role."""
    tokens: dict[str, dict[str, int]] = {}
    wall: dict[str, float] = {}
    for u in view.query("Usage", run_id=run_id):
        by_type = tokens.setdefault(u["role"], {})
        for kind, count in u["tokens"].items():
            by_type[kind] = by_type.get(kind, 0) + count
        wall[u["role"]] = wall.get(u["role"], 0.0) + u.get("wall_clock_s", 0.0)
    return {"tokens": tokens, "wall_clock_s": wall}


def total_tokens(usage: dict) -> int | None:
    """The tokens of every role and type in `usage` (as `usage` gives it);
    None when there is no usage record: nothing recorded is not zero tokens."""
    by_role = usage["tokens"]
    return sum(sum(by_type.values()) for by_type in by_role.values()) if by_role else None


def joined_coverage(view, cases: Iterable[tuple[Pack, dict[str, Any], dict[str, dict]]]
                    ) -> dict[str, int]:
    """How much of several runs' tiers a score covers, each instance counted
    once: the distinct instances of the runs, and those with a verified
    result in any of them. `cases` are `(pack, run, best)` triples."""
    instances: set[str] = set()
    covered: set[str] = set()
    for pack, run, best in cases:
        instances |= {i.id for i in units.instances(view, pack, run)}
        covered |= set(best)
    return {"covered": len(covered), "instances": len(instances)}
