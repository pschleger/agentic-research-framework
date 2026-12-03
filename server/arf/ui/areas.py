"""The content of the project's areas from a replayed record: the statistics
over its cases. Pure functions over a `Record`; the figures come from
`arf.figures`."""
from __future__ import annotations

from typing import Callable

from arf import figures
from arf.pack import Pack
from arf.ui import case, views
from arf.ui.record import Record

DEAD_ENDS = ("refuted", "closed", "expired")


def statistics(record: Record, pack_of: Callable[[dict], Pack | None],
               include_hidden: bool = False) -> dict:
    """What the project's cases add up to, per pack and in all. Hidden cases
    are left out unless `include_hidden`; `hidden` counts them either way."""
    ledger = record.ledger
    runs = ledger.query("Run")
    hidden = sum(1 for r in runs if r.get("hidden") is True)
    counted = [r for r in runs if include_hidden or r.get("hidden") is not True]
    pack_by_run = {r["id"]: r["pack"] for r in counted}
    belongs = case.belonging(ledger)
    span: dict[str, list[str]] = {}  # pack -> its events' times, first and last
    for event in record.events:
        for pack in {pack_by_run[run] for run in belongs(event) if run in pack_by_run}:
            seen = span.setdefault(pack, [event["at"], event["at"]])
            seen[0], seen[1] = min(seen[0], event["at"]), max(seen[1], event["at"])

    defects = ledger.query("Defect")
    roles: dict[str, dict] = {}
    rows = []
    for name in sorted({r["pack"] for r in counted}):
        mine = [r for r in counted if r["pack"] == name]
        packs = [pack_of(r) for r in mine]
        cases = [(p, r, views.best_of(ledger, r, p)) for r, p in zip(mine, packs)
                 if p is not None]
        reach = (figures.joined_coverage(cases) if len(cases) == len(mine)
                 else {"covered": None, "instances": None})
        attempts = [a for r in mine for a in ledger.query("Attempt", run_id=r["id"])]
        tokens, wall, used = 0, 0.0, False
        for run in mine:
            used_by = figures.usage(ledger, run["id"])
            used = used or bool(used_by["tokens"])
            for role, by_kind in used_by["tokens"].items():
                total = roles.setdefault(role, {"role": role, "tokens": {}, "wall_clock_s": 0.0})
                for kind, count in by_kind.items():
                    total["tokens"][kind] = total["tokens"].get(kind, 0) + count
                tokens += sum(by_kind.values())
            for role, seconds in used_by["wall_clock_s"].items():
                roles.setdefault(role, {"role": role, "tokens": {}, "wall_clock_s": 0.0})[
                    "wall_clock_s"] += seconds
                wall += seconds
        first, last = span.get(name, [None, None])
        rows.append({
            "pack": name, "cases": len(mine),
            "running": sum(1 for r in mine if r["state"] == "open"),
            **reach,
            "accepted": sum(1 for a in attempts if a["state"] == "accepted"),
            "dead_ends": sum(1 for a in attempts if a["state"] in DEAD_ENDS),
            "defects": sum(1 for d in defects if d["attempt_id"] in {a["id"] for a in attempts}),
            "tokens": tokens if used else None,
            "agent_time_s": wall, "first_at": first, "last_at": last})
    return {"packs": rows, "total": _total(rows),
            "roles": [roles[role] for role in sorted(roles)], "hidden": hidden}


def _total(rows: list[dict]) -> dict:
    def summed(field: str) -> int | None:
        values = [row[field] for row in rows]
        return None if any(v is None for v in values) else sum(values)
    used = [row["tokens"] for row in rows if row["tokens"] is not None]
    firsts = [row["first_at"] for row in rows if row["first_at"]]
    lasts = [row["last_at"] for row in rows if row["last_at"]]
    return {"pack": None, "cases": summed("cases"), "running": summed("running"),
            "covered": summed("covered"), "instances": summed("instances"),
            "accepted": summed("accepted"), "dead_ends": summed("dead_ends"),
            "defects": summed("defects"), "tokens": sum(used) if used else None,
            "agent_time_s": sum((row["agent_time_s"] for row in rows), 0.0),
            "first_at": min(firsts) if firsts else None,
            "last_at": max(lasts) if lasts else None}
