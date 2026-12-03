"""The content of the project's areas from a replayed record: the statistics
over its cases. Pure functions over a `Record`; the figures come from
`arf.figures`."""
from __future__ import annotations

from pathlib import Path
from typing import Callable

from arf import figures, holdings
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
    names = holdings.pack_names(ledger)
    held = {name: holdings.pack_records(ledger, name) for name in names}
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
    named = {name: holdings.named_hashes(records) for name, records in held.items()}
    on_disk = {name: {sha for sha in shas if _regular(_artifact_path(arf, sha))}
               for name, shas in named.items()}

    packs = []
    for name in names:
        records = held[name]
        runs = []
        for run in records["Run"]:
            moments = times.get(run["id"], {})
            runs.append({"id": run["id"], "tier": run["tier"], "state": run["state"],
                         "hidden": run.get("hidden") is True, "ended_at": moments.get("ended"),
                         "events": per_run.get(run["id"], 0),
                         "runs_bytes": project.disk(project.root / "runs" / run["id"]),
                         "_started": moments.get("created") or ""})
        runs.sort(key=lambda r: (r["_started"], r["id"]), reverse=True)
        for r in runs:
            del r["_started"]
        elsewhere = set().union(*(on_disk[o] for o in names if o != name))
        sizes = [project.disk(_artifact_path(arf, sha)) for sha in on_disk[name]]
        run_sizes = [r["runs_bytes"] for r in runs if r["runs_bytes"] is not None]
        source = project.root / "packs" / name
        packs.append({
            "pack": name, "source": source.is_dir(), "source_bytes": project.disk(source),
            "cases": len(runs), "running": sum(1 for r in runs if r["state"] == "open"),
            "hidden": sum(1 for r in runs if r["hidden"]),
            "last_at": pack_events[name][1], "events": pack_events[name][0],
            "records": {kind: len(rows) for kind, rows in records.items() if rows},
            "artifacts": len(on_disk[name]),
            "artifacts_bytes": None if None in sizes else sum(sizes),
            "shared_artifacts": len(on_disk[name] & elsewhere),
            "runs_bytes": sum(run_sizes) if run_sizes else None, "runs": runs})
    return {"project": head, "packs": packs}


def _artifact_path(arf: Path, sha: str) -> Path:
    return arf / "artifacts" / sha[:2] / sha


def _regular(path: Path) -> bool:
    return path.is_file() and not path.is_symlink()
