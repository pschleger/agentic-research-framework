"""The content of the project's areas from a replayed record: the statistics
over its cases. Pure functions over a `Record`; the figures come from
`arf.figures`."""
from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import Callable

from arf import figures, holdings, units
from arf.pack import Pack
from arf.ui import case, views
from arf.ui.record import Record

DEAD_ENDS = ("refuted", "closed", "expired")


def statistics(record: Record, pack_of: Callable[[dict], Pack | None],
               include_hidden: bool = False) -> dict:
    """What the project's cases add up to, per pack and in all. Hidden cases
    are left out unless `include_hidden`; `hidden` counts them either way.
    Where every case counted takes its instances from its pack's source,
    `units` gives the units verified of the units taken (see `_units`); it is
    None otherwise."""
    ledger = record.ledger
    runs = ledger.query("Run")
    hidden = sum(1 for r in runs if r.get("hidden") is True)
    counted = [r for r in runs if include_hidden or r.get("hidden") is not True]
    pack_by_run = {r["id"]: r["pack"] for r in counted}
    belongs = case.belonging(ledger)
    # A pack's events that belong to no run (a decision about its target, say)
    # count towards its activity as well.
    loose: dict[tuple[str, str], set[str]] = {}
    for pack, records in holdings.partition(ledger).items():
        for kind, held in records.items():
            for row in held:
                loose.setdefault((kind, row["id"]), set()).add(pack)
    span: dict[str, list[str]] = {}  # pack -> its events' times, first and last
    for event in record.events:
        runs_of = belongs(event)
        packs = ({pack_by_run[run] for run in runs_of if run in pack_by_run} if runs_of
                 else loose.get((event["kind"], event["id"]), set()))
        for pack in packs:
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
        whole = len(cases) == len(mine)
        reach = (figures.joined_coverage(ledger, cases) if whole
                 else {"covered": None, "instances": None})
        attempts = [a for r in mine for a in ledger.query("Attempt", run_id=r["id"])]
        attempt_ids = {a["id"] for a in attempts}
        # Neither tokens nor agent time without a usage record: nothing recorded is not zero.
        tokens: int | None = None
        wall: float | None = None
        for run in mine:
            used_by = figures.usage(ledger, run["id"])
            count = figures.total_tokens(used_by)
            if count is not None:
                tokens = (tokens or 0) + count
                wall = (wall or 0.0) + sum(used_by["wall_clock_s"].values())
            for role, by_kind in used_by["tokens"].items():
                total = roles.setdefault(role, {"role": role, "tokens": {}, "wall_clock_s": 0.0})
                for kind, n in by_kind.items():
                    total["tokens"][kind] = total["tokens"].get(kind, 0) + n
            for role, seconds in used_by["wall_clock_s"].items():
                roles.setdefault(role, {"role": role, "tokens": {}, "wall_clock_s": 0.0})[
                    "wall_clock_s"] += seconds
        first, last = span.get(name, [None, None])
        rows.append({
            "pack": name, "cases": len(mine),
            "running": sum(1 for r in mine if r["state"] == "open"),
            **reach,
            "accepted": sum(1 for a in attempts if a["state"] == "accepted"),
            "dead_ends": sum(1 for a in attempts if a["state"] in DEAD_ENDS),
            "defects": sum(1 for d in defects if d["attempt_id"] in attempt_ids),
            "tokens": tokens, "agent_time_s": wall, "first_at": first, "last_at": last,
            "units": _units(ledger, cases) if whole else None})
    return {"packs": rows, "total": _total(rows),
            "roles": [roles[role] for role in sorted(roles)], "hidden": hidden}


def _units(ledger, cases: list[tuple]) -> dict | None:
    """The units several runs took, each unit counted once, and those with a
    verified or accepted result in any of them; None unless every run takes
    its instances from its pack's source. `cases` are `(pack, run, best)`."""
    if not cases or not all(units.sourced(pack, run) for pack, run, _ in cases):
        return None
    taken: set[str] = set()
    verified: set[str] = set()
    for _, run, _ in cases:
        mine = {u["unit"] for u in ledger.query("Unit", run_id=run["id"])}
        taken |= mine
        verified |= {a["instance"] for a in ledger.query("Attempt", run_id=run["id"])
                     if a["state"] in ("verified", "accepted")
                     and a["target_id"] == run["scoring_target_id"]} & mine
    return {"verified": len(verified), "taken": len(taken)}


def _total(rows: list[dict]) -> dict:
    def summed(field: str) -> int | None:
        values = [row[field] for row in rows]
        return None if any(v is None for v in values) else sum(values)

    def recorded(field: str) -> int | float | None:
        values = [row[field] for row in rows if row[field] is not None]
        return sum(values) if values else None
    counted = [row["units"] for row in rows]
    firsts = [row["first_at"] for row in rows if row["first_at"]]
    lasts = [row["last_at"] for row in rows if row["last_at"]]
    return {"pack": None, "cases": summed("cases"), "running": summed("running"),
            "covered": summed("covered"), "instances": summed("instances"),
            "accepted": summed("accepted"), "dead_ends": summed("dead_ends"),
            "defects": summed("defects"), "tokens": recorded("tokens"),
            "agent_time_s": recorded("agent_time_s"),
            "first_at": min(firsts) if firsts else None,
            "last_at": max(lasts) if lasts else None,
            "units": ({"verified": sum(u["verified"] for u in counted),
                       "taken": sum(u["taken"] for u in counted)}
                      if counted and None not in counted else None)}


def instance(record: Record, project) -> dict:
    """What the project holds, pack by pack, with sizes on disk. A pack's entry
    lists what removing the pack would take: its source, its records and
    events, the artifacts they name and its cases' working files. Hidden cases
    are listed, marked."""
    status = views.project(project.status(), record)
    arf = project.arf
    kept = "cyoda" if status["store"] == "cyoda" else "ledger" if status["store"] == "file" else None
    ports = project.ports()
    head = {"store": status["store"], "instance": status["instance"],
            "ports": ports if status["store"] == "cyoda" else None,
            "last_seq": status["last_seq"], "problem": status["problem"],
            "record_bytes": project.disk(arf / kept) if kept else None,
            "artifacts_bytes": project.disk(arf / "artifacts"),
            "packs_bytes": project.disk(arf / "packs")}

    ledger = record.ledger
    belongs = case.belonging(ledger)
    held = holdings.partition(ledger)
    names = sorted(held)
    owners: dict[tuple[str, str], list[str]] = {}  # (kind, id) -> the packs holding it
    for name, records in held.items():
        for kind, rows in records.items():
            for row in rows:
                owners.setdefault((kind, row["id"]), []).append(name)
    per_run: dict[str, int] = {}
    times: dict[str, dict[str, str]] = {}  # run -> "created"/"ended" -> time
    pack_events: dict[str, list] = {name: [0, None] for name in names}  # count, last time
    for event in record.events:
        for run in belongs(event):
            per_run[run] = per_run.get(run, 0) + 1
        for name in owners.get((event["kind"], event["id"]), ()):
            pack_events[name][0] += 1
            pack_events[name][1] = event["at"]
        moment = views.run_moment(event)
        if moment:
            times.setdefault(event["id"], {})[moment] = event["at"]
    on_disk = {name: {sha for sha in holdings.named_hashes(records)
                      if _regular(project, holdings.artifact_path(arf, sha))}
               for name, records in held.items()}
    holders = Counter(sha for shas in on_disk.values() for sha in shas)  # hash -> packs naming it

    packs = []
    for name in names:
        records = held[name]
        where = holdings.paths(project.root, name, [run["id"] for run in records["Run"]])
        runs = []
        for run in records["Run"]:
            moments = times.get(run["id"], {})
            runs.append({"id": run["id"], "tier": run["tier"], "state": run["state"],
                         "hidden": run.get("hidden") is True, "ended_at": moments.get("ended"),
                         "events": per_run.get(run["id"], 0),
                         "runs_bytes": _size(project, where["runs"].get(run["id"])),
                         "_started": moments.get("created") or ""})
        runs.sort(key=lambda r: (r["_started"], r["id"]), reverse=True)
        for r in runs:
            del r["_started"]
        sizes = [project.disk(holdings.artifact_path(arf, sha)) for sha in on_disk[name]]
        run_sizes = [r["runs_bytes"] for r in runs if r["runs_bytes"] is not None]
        source = where["source"]
        packs.append({
            "pack": name, "source": source is not None and source.is_dir(),
            "source_bytes": _size(project, source),
            "cases": len(runs), "running": sum(1 for r in runs if r["state"] == "open"),
            "hidden": sum(1 for r in runs if r["hidden"]),
            "last_at": pack_events[name][1], "events": pack_events[name][0],
            "records": {kind: len(rows) for kind, rows in records.items() if rows},
            "artifacts": len(on_disk[name]),
            "artifacts_bytes": None if None in sizes else sum(sizes),
            "shared_artifacts": sum(1 for sha in on_disk[name] if holders[sha] > 1),
            "runs_bytes": sum(run_sizes) if run_sizes else None, "runs": runs})
    return {"project": head, "packs": packs}


def _size(project, path: Path | None) -> int | None:
    return None if path is None else project.disk(path)


def _regular(project, path: Path | None) -> bool:
    """Whether an artifact's file is there to count: measured (so neither a
    link nor missing; kept for a while, like every size) and not a directory."""
    return path is not None and project.disk(path) is not None and not path.is_dir()
