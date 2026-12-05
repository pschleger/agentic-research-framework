"""`arf-replay`: run every check an export records again, from the export alone.

An export (see `LedgerService.export`) holds the ledger's event log, the
artifacts the run's records name, the pack copies its checks used, its branch
definitions, and `export.json`, which names the run and counts the events.
Replay verifies that the log is whole (its hash chain, and the count in
`export.json`) and replays it under the ledger's rules, then runs each
CheckRun again: the candidate and the checker come from `artifacts/`, the pack
copy from `packs/`, and each is used only once its hash matches the one
recorded. Held-out data is not part of an export; a reviewer who has it names
its directory, which is used once its tree hash matches. A check that used a workspace is run only
when the reviewer names a directory to serve as it. The check runs as
the service runs it (`arf.verifier.execute_check`), and its verdict and score
are compared with the recorded ones.

`load_export` is that loading and verifying on its own, for anything else
that reads an export (`arf.report`); `artifact_name`, `pack_copy_name` and
`check_command` name the files of an export and a recorded check's command.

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

from .ledger import ChainError, GuardError
from .ledger.eventstore import EventLedger
from .pack import CHECK_BUILTINS, PackError, fill, load_pack, placeholders, tree_hash
from .verifier import CheckOutcome, execute_check

HASH = re.compile(r"[0-9a-f]{64}")

LABELS = {"reproduced": "reproduced", "different": "different",
          "could_not_run": "could not be run"}


@dataclass(frozen=True)
class Replayed:
    """One recorded check run again. `outcome` is `reproduced` (the verdict
    and score recorded), `different` (the check ran and gave another verdict
    or score) or `could_not_run` (with the reason in `detail`). `target` is
    `scoring target` or `branch target <name> (<id>)`. `recorded_at` is when
    the check was recorded."""
    checkrun_id: str
    attempt_id: str
    verdict_then: str
    verdict_now: str | None
    outcome: str
    detail: str
    instance: str
    revision: int
    target: str
    score_then: float | None
    score_now: float | None
    recorded_at: str


class ExportRefused(Exception):
    """The export cannot be replayed as a whole: its log is incomplete, does
    not hold the run it names, or does not replay under the ledger's rules."""


class NotAnExport(ExportRefused):
    """The directory does not hold an export."""


class _CannotRun(Exception):
    """Why a check cannot be run again."""


class ExportLedger(EventLedger):
    """A ledger rebuilt in memory from an export's events, under the ledger's
    rules, for reading. Nothing is ever written to it."""

    def __init__(self, events: list[dict[str, Any]]) -> None:
        self._given = events
        super().__init__()

    def _load_events(self) -> list[dict[str, Any]]:
        return self._given

    def _append_event(self, event: dict[str, Any]) -> None:
        raise GuardError("an export is read, never written")


@dataclass(frozen=True)
class Export:
    """An export loaded for reading: its directory, its event log replayed
    into `ledger`, its `export.json` (`index`) and the run that file names
    (`run`)."""
    directory: Path
    ledger: ExportLedger
    index: dict[str, Any]
    run: dict[str, Any]


def load_export(export_dir: Path) -> Export:
    """Load an export and verify its event log: the hash chain, the count in
    `export.json`, the ledger's rules, and that the run it names is in the
    log. Raise NotAnExport for a directory that holds no export, ChainError
    for an altered log, and ExportRefused for a log that is incomplete, does
    not hold its run, or breaks the ledger's rules."""
    export_dir = Path(export_dir)
    events = _events(export_dir)
    index = _index(export_dir)
    if index.get("events") != len(events):
        raise ExportRefused(f"the event log in {export_dir} has {len(events)} events, but "
                            f"export.json records {index.get('events')}: the log is incomplete")
    try:
        ledger = ExportLedger(events)
    except (GuardError, ValueError, KeyError, TypeError) as exc:
        raise ExportRefused(f"the event log in {export_dir} does not replay under the "
                            f"ledger's rules: {exc}") from exc
    try:
        run = ledger.get("Run", index["run_id"])
    except KeyError:
        raise ExportRefused(f"export.json names run {index['run_id']}, which is not "
                            "in the event log") from None
    return Export(export_dir, ledger, index, run)


def artifact_name(sha256: str) -> str:
    """Where an artifact lies in an export, relative to the export directory."""
    return f"artifacts/{sha256[:2]}/{sha256}"


def pack_copy_name(name: str, digest: str) -> str:
    """Where a pack copy lies in an export, relative to the export directory."""
    return f"packs/{name}/{digest}"


def check_command(checkrun: dict[str, Any], candidate: Any, checker: Any, pack: Any,
                  heldout: Any = None, workspace: Any = None) -> list[str]:
    """The argv of a recorded check: its command template filled from its
    recorded parameters, with `candidate`, `checker`, `pack` and, for a check
    that reads held-out data or a workspace, `heldout` and `workspace` naming
    the files it runs on."""
    values = {**checkrun["params"], "candidate": candidate, "checker": checker, "pack": pack}
    if heldout is not None:
        values["heldout"] = heldout
    if workspace is not None:
        values["workspace"] = workspace
    return fill(checkrun["command_template"], values)


def replay(export_dir: Path, heldout: Path | None = None,
           workspace: Path | None = None) -> list[Replayed]:
    """Run every CheckRun of the exported run again. `heldout` is the
    held-out data directory, for checks that read it, and `workspace` the
    directory that serves as the workspace of checks that used one. Raise ChainError for
    an altered event log and ExportRefused for an export that cannot be
    replayed as a whole, in both cases before anything runs."""
    return _replay(Path(export_dir), heldout, workspace)[1]


def _replay(export_dir: Path, heldout: Path | None,
            workspace: Path | None = None) -> tuple[dict[str, Any], list[Replayed]]:
    """The run the export names and the checks run again."""
    loaded = load_export(export_dir)
    ledger, run = loaded.ledger, loaded.run
    times = {e["id"]: e["at"] for e in ledger.export()
             if e["op"] == "create" and e["kind"] == "CheckRun"}
    checks = []
    for checkrun in ledger.query("CheckRun"):
        attempt = ledger.get("Attempt", checkrun["attempt_id"])
        if attempt["run_id"] != run["id"]:
            continue
        target = ledger.get("Target", attempt["target_id"])
        checks.append((checkrun, attempt["instance"], target_label(target)))
    results = []
    for checkrun, instance, target in checks:
        def result(outcome: str, detail: str, outcome_now: CheckOutcome | None = None,
                   checkrun: dict[str, Any] = checkrun, instance: str = instance,
                   target: str = target) -> Replayed:
            return Replayed(checkrun["id"], checkrun["attempt_id"], checkrun["verdict"],
                            outcome_now.verdict if outcome_now else None, outcome, detail,
                            instance, checkrun["attempt_revision"], target,
                            checkrun.get("score"), outcome_now.score if outcome_now else None,
                            times[checkrun["id"]])
        try:
            results.append(_replay_check(export_dir, checkrun, heldout, workspace, result))
        except Exception as exc:  # one check's failure is that check's result
            results.append(result("could_not_run", f"this check could not be run again: "
                                                   f"{type(exc).__name__}: {exc}"))
    return run, results


def target_label(target: dict[str, Any]) -> str:
    """How a target is named to a reader: `scoring target`, or `branch
    target <name> (<id>)` after its definition's directory."""
    if target["role"] != "branch":
        return "scoring target"
    return f"branch target {Path(target.get('definition_path') or '').name} ({target['id']})"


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


def _index(export_dir: Path) -> dict[str, Any]:
    """`export.json`."""
    path = export_dir / "export.json"
    if not path.exists():
        raise NotAnExport(f"{export_dir} is not an export: it holds no export.json")
    try:
        index = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise NotAnExport(f"{path} cannot be read: {exc}") from exc
    if not (isinstance(index, dict) and isinstance(index.get("run_id"), str)
            and isinstance(index.get("arf_version"), str)):
        raise NotAnExport(f"{path} does not name the run it exports and the version that "
                          "wrote it")
    return index


def _artifact(export_dir: Path, sha256: Any, what: str) -> bytes:
    """The bytes of an exported artifact, once they match their hash."""
    if not (isinstance(sha256, str) and HASH.fullmatch(sha256)):
        raise _CannotRun(f"the record gives no valid hash for the {what}")
    name = artifact_name(sha256)
    try:
        data = (export_dir / name).read_bytes()
    except FileNotFoundError:
        raise _CannotRun(f"the {what} file is not in the export: {name} does not exist") \
            from None
    except OSError as exc:
        raise _CannotRun(f"the {what} file in the export, {name}, cannot be read: "
                         f"{exc.strerror}") from None
    if hashlib.sha256(data).hexdigest() != sha256:
        raise _CannotRun(f"the {what} file in the export, {name}, does not match the hash "
                         "recorded for it")
    return data


def _is_name(name: Any) -> bool:
    return isinstance(name, str) and name not in ("", ".", "..") and Path(name).name == name


def _heldout(heldout: Path | None, recorded: Any) -> Path:
    """The reviewer's held-out directory, once its tree hash is the one recorded."""
    if heldout is None:
        raise _CannotRun("this check reads the pack's held-out data, which an export does not "
                         "carry; run again with --heldout DIR pointing at that data (tree hash "
                         f"{recorded})")
    heldout = Path(heldout).resolve()
    if not heldout.is_dir():
        raise _CannotRun(f"the held-out directory {heldout} does not exist")
    if tree_hash(heldout) != recorded:
        raise _CannotRun(f"the held-out directory {heldout} does not match the hash recorded "
                         f"for the check's held-out data (tree hash {recorded})")
    return heldout


def _seconds(value: float) -> str:
    return f"{round(value, 1):g}s"


def _workspace(workspace: Path | None) -> Path:
    """The reviewer's workspace directory."""
    if workspace is None:
        raise _CannotRun("not replayed: needs a workspace; run again with --workspace DIR "
                         "pointing at one")
    workspace = Path(workspace).resolve()
    if not workspace.is_dir():
        raise _CannotRun(f"the workspace {workspace} does not exist")
    return workspace


def _replay_check(export_dir: Path, checkrun: dict[str, Any], heldout: Path | None,
                  workspace: Path | None, result) -> Replayed:
    template, params = checkrun["command_template"], dict(checkrun["params"])
    timeout = checkrun["timeout_s"]
    with tempfile.TemporaryDirectory(prefix="arf-replay-") as tmp:
        work = Path(tmp).resolve()
        pack, heldout_dir, workspace_dir, env_names = work / "pack", None, None, ()
        try:
            candidate = _artifact(export_dir, checkrun["candidate_sha256"], "candidate")
            checker = _artifact(export_dir, checkrun["checker_hash"], "checker")
            name, digest = checkrun["pack"], checkrun["pack_hash"]
            if not (_is_name(name) and _is_name(digest)):
                raise _CannotRun("the record does not name a pack copy")
            exported = export_dir / pack_copy_name(name, digest)
            if not exported.is_dir():
                raise _CannotRun(f"the pack copy {name} {digest} is not in the export: "
                                 f"{pack_copy_name(name, digest)} does not exist")
            # The check runs on a copy, so nothing it does reaches the export.
            shutil.copytree(exported, pack)
            if tree_hash(pack) != digest:
                raise _CannotRun(f"the pack copy in the export, {pack_copy_name(name, digest)}, "
                                 "does not match the hash recorded for it")
            definition = checkrun.get("definition_hash")
            if definition is not None:
                where = f"branches/{definition}"
                if not (_is_name(definition) and (export_dir / where).is_dir()):
                    raise _CannotRun(f"the branch definition is not in the export: {where} "
                                     "does not exist")
                if tree_hash(export_dir / where) != definition:
                    raise _CannotRun(f"the branch definition in the export, {where}, does not "
                                     "match the hash recorded for it")
            try:
                env_names = load_pack(pack).check_env
            except PackError as exc:
                raise _CannotRun(f"the pack copy in the export, {pack_copy_name(name, digest)}, "
                                 f"cannot be loaded, so the environment its check names is "
                                 f"unknown: {exc}") from exc
            unfilled = placeholders(template) - CHECK_BUILTINS - set(params)
            if "workspace" in unfilled or "workspace_rev" in checkrun:
                workspace_dir = _workspace(workspace)
                unfilled.discard("workspace")
            if "heldout" in unfilled:
                heldout_dir = _heldout(heldout, checkrun["heldout_hash"])
                unfilled.discard("heldout")
            if unfilled:
                raise _CannotRun(f"the command template uses {', '.join(sorted(unfilled))}, "
                                 "which the record does not give")
        except _CannotRun as exc:
            return result("could_not_run", str(exc))
        checker_file = work / "checker"
        checker_file.write_bytes(checker)
        checker_file.chmod(0o755)
        now = execute_check(
            lambda path: check_command(checkrun, path, checker_file, pack, heldout_dir,
                                         workspace_dir),
            candidate, checkrun["exit_codes"], checkrun["score_field"], timeout,
            env_names=env_names)
    return _compared(checkrun, now, timeout, result)


def _compared(checkrun: dict[str, Any], now: CheckOutcome, timeout: float, result) -> Replayed:
    """The check run again, compared with its record."""
    if now.not_started is not None:
        return result("could_not_run", f"the checker's program {now.not_started}")
    then, verdict = checkrun["verdict"], now.verdict
    took = _seconds(checkrun["duration_s"])
    if now.timed_out and checkrun["timed_out"]:
        return result("reproduced", f"timed out after {_seconds(timeout)}, as when recorded",
                      now)
    if now.timed_out:
        return result("different", f"{then} when recorded (took {took}); now it timed out "
                                   f"after {_seconds(timeout)}", now)
    if checkrun["timed_out"]:
        return result("different", f"timed out when recorded (took {took}); now it completes "
                                   f"in {_seconds(now.duration_s)} with {verdict}", now)
    if verdict != then:
        return result("different", f"{then} when recorded, {verdict} now", now)
    recorded = checkrun.get("score")
    if recorded is not None and now.score != recorded:
        return result("different", f"{then} with score {recorded} when recorded, {verdict} "
                                   f"with score {now.score} now", now)
    return result("reproduced", f"{verdict}, as recorded", now)


def exit_status(results: list[Replayed]) -> int:
    """0 when every check is reproduced, 1 when any is different, and 2 when
    none is different but some could not be run."""
    outcomes = {r.outcome for r in results}
    if "different" in outcomes:
        return 1
    return 2 if "could_not_run" in outcomes else 0


def _header(run: dict[str, Any]) -> str:
    line = f"Run {run['id']}, pack {run['pack']}, tier {run['tier']}: {run['state']}"
    if run["state"] == "ended":
        line += (f", final score {run.get('final_score')} covering {run.get('covered')} of "
                 f"{run.get('instances')} instances")
    return line


def _shown(verdict: str | None, score: float | None) -> str:
    return f"{verdict} (score {score})" if score is not None else str(verdict)


def _line(r: Replayed) -> str:
    """One check: what was checked, the verdict then and now, and the outcome.
    The detail is added where the verdicts alone do not explain it."""
    now = "not run now" if r.verdict_now is None else f"{_shown(r.verdict_now, r.score_now)} now"
    line = (f"{r.attempt_id} revision {r.revision}, instance {r.instance}, {r.target}: "
            f"{_shown(r.verdict_then, r.score_then)} when recorded at {r.recorded_at}, {now} "
            f"\N{EM DASH} {LABELS[r.outcome]}")
    if r.outcome == "could_not_run" or "error" in (r.verdict_then, r.verdict_now):
        line += f": {r.detail}"
    return f"{line} [{r.checkrun_id}]"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="arf-replay",
        description="Run every check recorded in an export again, from the export alone, "
                    "and say for each whether the recorded verdict and score are reproduced. "
                    "Exit status: 0 when every check is reproduced, 1 when any is different, "
                    "2 when none is different but some could not be run, or the export "
                    "cannot be replayed.")
    parser.add_argument("export", metavar="DIR", help="the export directory")
    parser.add_argument("--heldout", metavar="PATH", type=Path,
                        help="the pack's held-out data directory, for checks that read it")
    parser.add_argument("--workspace", metavar="PATH", type=Path,
                        help="a directory to serve as the workspace of checks that used one")
    parser.add_argument("--json", action="store_true",
                        help="print the results as a JSON list")
    args = parser.parse_args(argv)
    try:
        run, results = _replay(Path(args.export), args.heldout, args.workspace)
    except ChainError as exc:
        print(f"arf-replay: the event log in {args.export} has been altered, so nothing was "
              f"run: {exc}", file=sys.stderr)
        return 2
    except ExportRefused as exc:
        print(f"arf-replay: {exc}; nothing was run", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps([asdict(r) for r in results], indent=2))
        return exit_status(results)
    print(_header(run))
    for r in results:
        print(_line(r))
    if not results:
        print(f"Run {run['id']} records no checks, so there is nothing to run again.")
    else:
        counts = {outcome: sum(r.outcome == outcome for r in results) for outcome in LABELS}
        print(", ".join(f"{counts[o]} {LABELS[o]}" for o in LABELS))
    return exit_status(results)


if __name__ == "__main__":
    sys.exit(main())
