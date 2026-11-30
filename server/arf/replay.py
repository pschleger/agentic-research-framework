"""`arf-replay`: run every check an export records again, from the export alone.

An export (see `LedgerService.export`) holds the ledger's event log, the
artifacts the run's records name, the pack copies its checks used and its
branch definitions. Replay verifies the event log's hash chain and replays it
under the ledger's rules, then runs each CheckRun again: the candidate and the
checker come from `artifacts/`, the pack copy from `packs/`, and each is used
only once its hash matches the one recorded. The check runs as the service
runs it (`arf.verifier.execute_check`), and its verdict is compared with the
recorded one.

Replay needs no ledger service, plugin, Claude or Cyoda: only this package
and the programs the checkers' commands run. It writes nothing inside the
export directory.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import sys
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from .ledger import ChainError, FileLedger, GuardError
from .pack import CHECK_BUILTINS, fill, placeholders, tree_hash
from .verifier import execute_check

HASH = re.compile(r"[0-9a-f]{64}")

# What a CheckRun records so that it can be run again without the ledger.
REPLAYABLE = ("candidate_sha256", "checker_hash", "command_template", "params", "pack",
              "pack_hash", "exit_codes", "timed_out")

LABELS = {"reproduced": "reproduced", "different": "different",
          "could_not_run": "could not be run"}


@dataclass(frozen=True)
class Replayed:
    """One recorded check run again. `outcome` is `reproduced` (the verdict
    recorded), `different` (the check ran and gave another verdict) or
    `could_not_run` (with the reason in `detail`)."""
    checkrun_id: str
    attempt_id: str
    verdict_then: str
    verdict_now: str | None
    outcome: str
    detail: str


class NotAnExport(Exception):
    """The directory does not hold an export."""


class _CannotRun(Exception):
    """Why a check cannot be run again."""


def replay(export_dir: Path, timeout: float = 600.0) -> list[Replayed]:
    """Run every CheckRun of the exported run again (every CheckRun in the
    log when the export does not name its run). `timeout` applies to a check
    whose record carries none. Raise NotAnExport for a directory that holds
    no export, and ChainError, before anything runs, for an altered event log."""
    export_dir = Path(export_dir)
    events = _events(export_dir)
    run_id = _exported_run(export_dir)
    with tempfile.TemporaryDirectory(prefix="arf-replay-ledger-") as tmp:
        ledger = FileLedger(Path(tmp) / "ledger")
        ledger.replay(events)
    checkruns = ledger.query("CheckRun")
    if run_id is not None:
        checkruns = [c for c in checkruns
                     if ledger.get("Attempt", c["attempt_id"])["run_id"] == run_id]
    return [_replay_check(export_dir, checkrun, timeout) for checkrun in checkruns]


def _events(export_dir: Path) -> list[dict[str, Any]]:
    path = export_dir / "events.jsonl"
    if not path.is_file():
        raise NotAnExport(f"{export_dir} is not an export: it holds no events.jsonl")
    events = []
    with path.open("rb") as f:
        for number, line in enumerate(f, start=1):
            if not line.strip():
                continue
            try:
                events.append(json.loads(line.decode("utf-8")))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise ChainError(f"{path}: line {number} is not valid JSON ({exc})") from exc
    return events


def _exported_run(export_dir: Path) -> str | None:
    """The run `export.json` names; None when the export has no export.json."""
    path = export_dir / "export.json"
    if not path.exists():
        return None
    try:
        index = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise NotAnExport(f"{path} cannot be read: {exc}") from exc
    run_id = index.get("run_id") if isinstance(index, dict) else None
    if not isinstance(run_id, str):
        raise NotAnExport(f"{path} does not name the run it exports")
    return run_id


def _artifact(export_dir: Path, sha256: Any, what: str) -> bytes:
    """The bytes of an exported artifact, once they match their hash."""
    if not (isinstance(sha256, str) and HASH.fullmatch(sha256)):
        raise _CannotRun(f"the record gives no valid hash for the {what}")
    try:
        data = (export_dir / "artifacts" / sha256[:2] / sha256).read_bytes()
    except OSError:
        raise _CannotRun(f"the {what} file (sha256 {sha256}) is not in the export") from None
    if hashlib.sha256(data).hexdigest() != sha256:
        raise _CannotRun(f"the {what} file in the export does not match the hash recorded "
                         "for it")
    return data


def _tree(directory: Path, digest: Any, what: str) -> Path:
    """`directory`, once its tree hash is `digest`."""
    if not directory.is_dir():
        raise _CannotRun(f"the {what} is not in the export")
    if tree_hash(directory) != digest:
        raise _CannotRun(f"the {what} in the export does not match the hash recorded for it")
    return directory


def _is_name(name: Any) -> bool:
    return isinstance(name, str) and name not in ("", ".", "..") and Path(name).name == name


def _replay_check(export_dir: Path, checkrun: dict[str, Any], timeout: float) -> Replayed:
    then = checkrun["verdict"]

    def result(outcome: str, detail: str, now: str | None = None) -> Replayed:
        return Replayed(checkrun["id"], checkrun["attempt_id"], then, now, outcome, detail)

    missing = [field for field in REPLAYABLE if field not in checkrun]
    if missing:
        return result("could_not_run", "the record predates replayable checks: it does not "
                                       f"record {', '.join(missing)}")
    template, params = checkrun["command_template"], checkrun["params"]
    timeout = checkrun.get("timeout_s") or timeout
    with tempfile.TemporaryDirectory(prefix="arf-replay-") as tmp:
        work = Path(tmp).resolve()
        try:
            candidate = _artifact(export_dir, checkrun["candidate_sha256"], "candidate")
            checker = _artifact(export_dir, checkrun["checker_hash"], "checker")
            if not (_is_name(checkrun["pack"]) and _is_name(checkrun["pack_hash"])):
                raise _CannotRun("the record does not name a pack copy")
            # The check runs on a copy, so nothing it does reaches the export.
            exported = export_dir / "packs" / checkrun["pack"] / checkrun["pack_hash"]
            if not exported.is_dir():
                raise _CannotRun(f"the pack copy {checkrun['pack']} {checkrun['pack_hash']} "
                                 "is not in the export")
            pack = work / "pack"
            shutil.copytree(exported, pack)
            _tree(pack, checkrun["pack_hash"], "pack copy")
            definition = checkrun.get("definition_hash")
            if definition is not None:
                if not _is_name(definition):
                    raise _CannotRun("the record does not name a branch definition")
                _tree(export_dir / "branches" / definition, definition, "branch definition")
            unfilled = placeholders(template) - CHECK_BUILTINS - set(params)
            if "heldout" in unfilled:
                raise _CannotRun("the check reads the pack's held-out data, which an export "
                                 "does not carry")
            if unfilled:
                raise _CannotRun(f"the command template uses {', '.join(sorted(unfilled))}, "
                                 "which the record does not give")
        except _CannotRun as exc:
            return result("could_not_run", str(exc))
        checker_path = work / "checker"
        checker_path.write_bytes(checker)
        checker_path.chmod(0o755)
        values = {**params, "checker": checker_path, "pack": pack}
        outcome = execute_check(lambda path: fill(template, {**values, "candidate": path}),
                                candidate, checkrun["exit_codes"], None, timeout)

    if outcome.not_started is not None:
        return result("could_not_run", f"the checker's program {outcome.not_started}")
    now = outcome.verdict
    timed_out_then = bool(checkrun["timed_out"])
    if outcome.timed_out and timed_out_then:
        return result("reproduced", f"timed out after {timeout:g}s, as when recorded", now)
    if outcome.timed_out:
        return result("different", f"{then} when recorded; now it timed out after "
                                   f"{timeout:g}s", now)
    if timed_out_then:
        return result("different", f"timed out when recorded; now it completes with {now}",
                      now)
    if now == then:
        return result("reproduced", f"{now}, as recorded", now)
    return result("different", f"{then} when recorded, {now} now", now)


def exit_status(results: list[Replayed]) -> int:
    """0 when every check is reproduced, 1 when any is different, and 2 when
    none is different but some could not be run."""
    outcomes = {r.outcome for r in results}
    if "different" in outcomes:
        return 1
    return 2 if "could_not_run" in outcomes else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="arf-replay",
        description="Run every check recorded in an export again, from the export alone, "
                    "and say for each whether the recorded verdict is reproduced. Exit "
                    "status: 0 when every check is reproduced, 1 when any is different, 2 "
                    "when none is different but some could not be run.")
    parser.add_argument("export", metavar="DIR", help="the export directory")
    parser.add_argument("--json", action="store_true",
                        help="print the results as a JSON list")
    args = parser.parse_args(argv)
    try:
        results = replay(Path(args.export))
    except NotAnExport as exc:
        print(f"arf-replay: {exc}", file=sys.stderr)
        return 2
    except ChainError as exc:
        print(f"arf-replay: the event log in {args.export} has been altered, so nothing was "
              f"run: {exc}", file=sys.stderr)
        return 2
    except (GuardError, ValueError, KeyError) as exc:
        print(f"arf-replay: the event log in {args.export} does not replay under the "
              f"ledger's rules, so nothing was run: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps([asdict(r) for r in results], indent=2))
    else:
        for r in results:
            print(f"{r.checkrun_id} (attempt {r.attempt_id}): {LABELS[r.outcome]}: {r.detail}")
        counts = {outcome: sum(r.outcome == outcome for r in results) for outcome in LABELS}
        print(", ".join(f"{counts[o]} {LABELS[o]}" for o in LABELS))
    return exit_status(results)


if __name__ == "__main__":
    sys.exit(main())
