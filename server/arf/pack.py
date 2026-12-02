"""Problem pack manifests.

A pack is a directory holding `pack.toml`, a specification, fixtures and a
checker. The core never interprets a pack's instance parameters: it fills them
into the checker's command template and runs the result as an argv list.
"""
from __future__ import annotations

import copy
import hashlib
import re
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

from .ledger.interface import VERDICTS

PLACEHOLDER = re.compile(r"\{(\w+)\}")
CHECK_BUILTINS = {"candidate", "checker", "pack"}
REPRODUCE_BUILTINS = {"candidate", "trace", "checker", "pack"}
AGGREGATES = ("sum", "min", "max")
DIRECTIONS = ("lower", "higher")

REQUIRED_KEYS: dict[str, tuple[str, ...]] = {
    "pack": ("name", "version", "spec"),
    "target": ("version", "statement", "claim_format"),
    "checker": ("command", "sha256", "path", "exit_codes"),
    "self_test": ("fixtures",),
    "score": ("per_instance", "aggregate", "better"),
    "access": ("agents_read", "agents_run", "withheld"),
}


class PackError(Exception):
    """A pack manifest does not conform. `problems` lists every fault found."""

    def __init__(self, root: Path, problems: list[str]) -> None:
        self.root = root
        self.problems = problems
        super().__init__(f"{root}: " + "; ".join(problems))


@dataclass(frozen=True)
class Instance:
    id: str
    params: dict[str, Any]
    starting: Path | None


def fill(template: list[str], values: dict[str, Any]) -> list[str]:
    """Substitute placeholders. Each template element stays one argv element
    whatever the value contains."""
    return [PLACEHOLDER.sub(lambda m: str(values[m.group(1)]), part) for part in template]


def aggregate(name: str, scores: list[float]) -> float:
    """A pack's aggregate (`sum`, `min` or `max`) over per-instance scores."""
    return {"sum": sum, "min": min, "max": max}[name](scores)


def placeholders(template: list[str]) -> set[str]:
    """The names of the placeholders a command template uses."""
    return {name for part in template for name in PLACEHOLDER.findall(part)}


def verdict_for(exit_codes: Mapping[str, str], exit_code: int) -> str:
    """The verdict an exit-code map gives an exit code; `error` for one it
    does not name."""
    return exit_codes.get(str(exit_code), "error")


def tree_hash(root: Path) -> str:
    """SHA-256 over every file under `root`: each file's relative POSIX path,
    its size and its bytes, in path order."""
    digest = hashlib.sha256()
    files = sorted((p.relative_to(root).as_posix(), p) for p in Path(root).rglob("*")
                   if p.is_file())
    for name, path in files:
        data = path.read_bytes()
        digest.update(f"{name}\0{len(data)}\0".encode("utf-8"))
        digest.update(data)
    return digest.hexdigest()


def _is_argv(value: Any) -> bool:
    return isinstance(value, list) and bool(value) and all(isinstance(v, str) for v in value)


class Pack:
    def __init__(self, root: Path, manifest: dict[str, Any]) -> None:
        self.root = root
        self.manifest = manifest
        self.name: str = manifest["pack"]["name"]
        self.version: str = manifest["pack"]["version"]
        self.spec_path: Path = root / manifest["pack"]["spec"]
        target = manifest["target"]
        self.target_version: int = target["version"]
        self.statement: str = target["statement"]
        self.claim_format: str = target["claim_format"]
        checker = manifest["checker"]
        self.command: list[str] = list(checker["command"])
        self.checker_path: Path = root / checker["path"]
        self.checker_sha256: str = checker["sha256"]
        self.checker_authors: list[str] = list(checker.get("authors", []))
        self.score_field: str | None = checker.get("score_field")
        self.exit_codes: dict[str, str] = dict(checker["exit_codes"])
        self.fixtures_path: Path = root / manifest["self_test"]["fixtures"]
        review = manifest.get("review", {})
        self.required_reviews: int = review.get("required", 0)
        self.reproduce: list[str] | None = review.get("reproduce")
        self.per_instance: str = manifest["score"]["per_instance"]
        self.aggregate: str = manifest["score"]["aggregate"]
        self.better: str = manifest["score"]["better"]
        self.baseline_rev: str = str(manifest.get("baseline", {}).get("revision", ""))
        # Where the held-out data is kept, which the person chooses.
        heldout = manifest.get("heldout")
        self.heldout: str | None = heldout["path"] if isinstance(heldout, dict) else None
        self._tiers: dict[str, list[Instance]] = {
            tier: [Instance(i["id"], dict(i.get("params", {})),
                            root / i["starting"] if i.get("starting") else None)
                   for i in table.get("instances", [])]
            for tier, table in manifest.get("tiers", {}).items()
        }

    # ---- instances ----------------------------------------------------
    def tiers(self) -> list[str]:
        return list(self._tiers)

    def instances(self, tier: str) -> list[Instance]:
        if tier not in self._tiers:
            raise KeyError(f"pack {self.name} has no tier {tier!r}")
        return list(self._tiers[tier])

    def instance(self, instance_id: str) -> Instance:
        for instances in self._tiers.values():
            for inst in instances:
                if inst.id == instance_id:
                    return inst
        raise KeyError(f"pack {self.name} has no instance {instance_id!r}")

    def required_reviews_for(self, tier: str) -> int:
        return self.manifest["tiers"][tier].get("required_reviews", self.required_reviews)

    def command_problems(self, command: Any) -> list[str]:
        """Faults in a checker command template offered for this pack."""
        instances = [{"id": i.id, "params": i.params}
                     for tier in self._tiers.values() for i in tier]
        return command_problems(command, instances, heldout=self.heldout is not None)

    # ---- command lines ------------------------------------------------
    def check_argv(self, instance_id: str, candidate: Path, command: list[str] | None = None,
                   checker: Path | None = None, heldout: Path | None = None) -> list[str]:
        """The checker's argv for one instance and candidate file. `command` and
        `checker` replace the manifest's template and checker file, for a
        checker held outside the pack. `heldout` fills `{heldout}`."""
        values = {**self.instance(instance_id).params, "candidate": candidate,
                  "checker": checker or self.checker_path, "pack": self.root}
        if heldout is not None:
            values["heldout"] = heldout
        return fill(command or self.command, values)

    def selftest_argv(self, command: list[str] | None = None,
                      checker: Path | None = None) -> list[str]:
        """The command the self-test runs: the template up to and including
        `{checker}`. Each fixture case supplies the remaining arguments."""
        template = command or self.command
        end = next(i for i, part in enumerate(template) if "{checker}" in part) + 1
        return fill(template[:end], {"checker": checker or self.checker_path, "pack": self.root})

    def reproduce_argv(self, candidate: Path, trace: Path,
                       checker: Path | None = None) -> list[str] | None:
        """The reproduce command's argv. `checker` replaces the manifest's
        checker file, for a checker held outside the pack."""
        if self.reproduce is None:
            return None
        return fill(self.reproduce, {"candidate": candidate, "trace": trace,
                                     "checker": checker or self.checker_path,
                                     "pack": self.root})

    def verdict_for(self, exit_code: int) -> str:
        return verdict_for(self.exit_codes, exit_code)

    # ---- revisions ----------------------------------------------------
    def tree_hash(self) -> str:
        """SHA-256 over every file in the pack directory."""
        return tree_hash(self.root)

    def content_hash(self) -> str:
        """SHA-256 over the manifest and the specification."""
        digest = hashlib.sha256()
        for path in (self.root / "pack.toml", self.spec_path):
            digest.update(path.read_bytes())
        return digest.hexdigest()

    def fixture_rev(self) -> str:
        """SHA-256 over every fixture file's relative path and bytes."""
        digest = hashlib.sha256()
        for path in sorted(p for p in self.fixtures_path.rglob("*") if p.is_file()):
            digest.update(path.relative_to(self.fixtures_path).as_posix().encode("utf-8"))
            digest.update(b"\0")
            digest.update(path.read_bytes())
        return digest.hexdigest()


def command_problems(command: Any, instances: list[dict[str, Any]],
                     heldout: bool = False) -> list[str]:
    """Faults in a checker command template, given the instances it must serve.
    `heldout` says whether the pack has a [heldout] table, which `{heldout}`
    needs."""
    if not _is_argv(command):
        return ["command must be a non-empty list of strings"]
    problems = []
    names = placeholders(command)
    for required in ("checker", "candidate"):
        if required not in names:
            problems.append(f"command does not use {{{required}}}")
    if "heldout" in names and not heldout:
        problems.append("command placeholder {heldout} needs a [heldout] table")
    for name in sorted(names - CHECK_BUILTINS - {"heldout"}):
        lacking = [i["id"] for i in instances if name not in i.get("params", {})]
        if lacking or not instances:
            where = ", ".join(lacking) if lacking else "any instance"
            problems.append(f"command placeholder {{{name}}} is not a parameter of {where}")
    return problems


def exit_code_problems(codes: Any) -> list[str]:
    """Faults in a checker's map from exit codes to verdicts."""
    if not isinstance(codes, dict):
        return ["[checker.exit_codes] must be a table"]
    return [f"[checker.exit_codes] {code} maps to unknown verdict {verdict!r}"
            for code, verdict in codes.items() if verdict not in VERDICTS]


def _problems(root: Path, m: dict[str, Any]) -> list[str]:
    problems: list[str] = []
    for table, keys in REQUIRED_KEYS.items():
        if not isinstance(m.get(table), dict):
            problems.append(f"missing table [{table}]")
            continue
        for key in keys:
            if key not in m[table]:
                problems.append(f"[{table}] is missing {key}")

    pack, target, checker = m.get("pack", {}), m.get("target", {}), m.get("checker", {})
    if "spec" in pack and not (root / str(pack["spec"])).is_file():
        problems.append(f"[pack] spec {pack['spec']!r} is not a file")
    if "version" in target and not isinstance(target["version"], int):
        problems.append("[target] version must be an integer")

    instances: list[dict[str, Any]] = []
    tiers = m.get("tiers", {})
    if not isinstance(tiers, dict) or not tiers:
        problems.append("no [tiers.<name>] table")
        tiers = {}
    seen: set[str] = set()
    for tier, table in tiers.items():
        entries = table.get("instances") if isinstance(table, dict) else None
        if not isinstance(entries, list):
            problems.append(f"[tiers.{tier}] is missing instances")
            continue
        for inst in entries:
            if not isinstance(inst, dict) or not isinstance(inst.get("id"), str):
                problems.append(f"[tiers.{tier}] has an instance without an id")
                continue
            if inst["id"] in seen:
                problems.append(f"instance id {inst['id']!r} is used more than once")
            seen.add(inst["id"])
            if not isinstance(inst.get("params", {}), dict):
                problems.append(f"instance {inst['id']}: params must be a table")
                continue
            if inst.get("starting") and not (root / inst["starting"]).is_file():
                problems.append(f"instance {inst['id']}: starting {inst['starting']!r} is not a file")
            instances.append(inst)

    if "heldout" in m and not isinstance(m["heldout"], dict):
        problems.append("[heldout] must be a table")
    elif "heldout" in m and not isinstance(m["heldout"].get("path"), str):
        problems.append("[heldout] is missing path")
    if "command" in checker:
        problems += [f"[checker] {p}" for p in command_problems(
            checker["command"], instances, heldout=isinstance(m.get("heldout"), dict))]
    for key in ("sha256", "path"):
        if key in checker and not isinstance(checker[key], str):
            problems.append(f"[checker] {key} must be a string")
    authors = checker.get("authors")
    if authors is not None and not (isinstance(authors, list)
                                    and all(isinstance(a, str) and a for a in authors)):
        problems.append("[checker] authors must be a list of agent IDs")
    elif checker.get("sha256") and not authors:
        problems.append("[checker] a shipped checker hash needs the authors who wrote it")
    if "exit_codes" in checker:
        problems += exit_code_problems(checker["exit_codes"])

    review = m.get("review", {})
    if not isinstance(review.get("required", 0), int):
        problems.append("[review] required must be an integer")
    if "reproduce" in review:
        if not _is_argv(review["reproduce"]):
            problems.append("[review] reproduce must be a non-empty list of strings")
        else:
            for name in sorted(placeholders(review["reproduce"]) - REPRODUCE_BUILTINS):
                problems.append(f"[review] reproduce placeholder {{{name}}} is not known")

    score = m.get("score", {})
    if "aggregate" in score and score["aggregate"] not in AGGREGATES:
        problems.append(f"[score] aggregate must be one of {', '.join(AGGREGATES)}")
    if "better" in score and score["better"] not in DIRECTIONS:
        problems.append(f"[score] better must be one of {', '.join(DIRECTIONS)}")
    return problems


def load_pack(root: str | Path) -> Pack:
    """Load and validate a pack. Raise PackError listing every problem found."""
    root = Path(root)
    manifest_path = root / "pack.toml"
    try:
        manifest = tomllib.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise PackError(root, [f"cannot read pack.toml: {exc}"]) from exc
    problems = _problems(root, manifest)
    if problems:
        raise PackError(root, problems)
    return Pack(root, manifest)


@dataclass(frozen=True)
class Branch:
    """What a branch target's definition changes about its run's pack: the
    format of a claim, the checker's command template, its exit codes and
    its score field. The definition's fixtures are kept beside it."""
    claim_format: str
    command: list[str]
    exit_codes: dict[str, str]
    score_field: str | None

    def applied_to(self, pack: Pack, fixtures: Path | None = None) -> Pack:
        """`pack` as the branch's checks see it: its instances, with the
        branch's command, verdicts and score field, and `fixtures` as the
        fixtures a draft's self-test runs."""
        view = copy.copy(pack)
        view.claim_format = self.claim_format
        view.command = list(self.command)
        view.exit_codes = dict(self.exit_codes)
        view.score_field = self.score_field
        if fixtures is not None:
            view.fixtures_path = fixtures
        return view


def load_branch(root: str | Path, pack: Pack) -> Branch:
    """Load and validate the branch definition in the directory `root`:
    `branch.toml` with `claim_format` and a `[checker]` table (`command`,
    optional `score_field`, `[checker.exit_codes]`), and `fixtures/` in the
    pack fixture format. The command must serve the instances of `pack`.
    Raise PackError listing every problem found."""
    root = Path(root)
    try:
        m = tomllib.loads((root / "branch.toml").read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise PackError(root, [f"cannot read branch.toml: {exc}"]) from exc
    problems = []
    if not (isinstance(m.get("claim_format"), str) and m["claim_format"]):
        problems.append("branch.toml has no claim_format")
    checker = m.get("checker")
    if not isinstance(checker, dict):
        problems.append("branch.toml has no [checker] table")
        checker = {}
    for key in ("command", "exit_codes"):
        if key not in checker:
            problems.append(f"[checker] is missing {key}")
    if "command" in checker:
        problems += [f"[checker] {p}" for p in pack.command_problems(checker["command"])]
    if "exit_codes" in checker:
        problems += exit_code_problems(checker["exit_codes"])
    if not isinstance(checker.get("score_field", ""), str):
        problems.append("[checker] score_field must be a string")
    fixtures = root / "fixtures"
    if not (fixtures.is_dir() and any((case / "case.toml").is_file()
                                      for case in fixtures.iterdir())):
        problems.append("there are no fixtures: fixtures/ holds no case with a case.toml")
    if problems:
        raise PackError(root, problems)
    return Branch(m["claim_format"], list(checker["command"]), dict(checker["exit_codes"]),
                  checker.get("score_field"))


def main(argv: list[str] | None = None) -> int:
    """arf-pack-validate PACK_DIR...: print each pack's problems; exit 1 if any."""
    dirs = sys.argv[1:] if argv is None else argv
    if not dirs:
        print("usage: arf-pack-validate PACK_DIR...", file=sys.stderr)
        return 2
    failed = False
    for d in dirs:
        try:
            load_pack(d)
        except PackError as exc:
            failed = True
            print(f"{d}: does not conform")
            for problem in exc.problems:
                print(f"  - {problem}")
        else:
            print(f"{d}: ok")
    return 1 if failed else 0
