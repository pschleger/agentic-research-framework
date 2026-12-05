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
from pathlib import Path, PurePosixPath
from typing import Any, Mapping

from .ledger.interface import VERDICTS

PLACEHOLDER = re.compile(r"\{(\w+)\}")
CHECK_BUILTINS = {"candidate", "checker", "pack"}
REPRODUCE_BUILTINS = {"candidate", "trace", "checker", "pack"}
RESERVED_PARAMS = {"pack", "workspace", "unit", "reason", "candidate", "checker", "heldout"}
SOURCE_NEXT_BUILTINS = {"pack", "workspace"}
SOURCE_BEAT_BUILTINS = {"pack", "workspace", "unit"}
SOURCE_RELEASE_BUILTINS = {"pack", "workspace", "unit", "reason"}
PUBLISH_BUILTINS = {"pack", "workspace", "unit", "candidate"}
WORKSPACE_BUILTINS = {"pack", "workspace"}
DEFAULT_BEAT_INTERVAL_S = 300
DEFAULT_SOURCE_TIMEOUT_S = 120
DEFAULT_PUBLISH_TIMEOUT_S = 600
DEFAULT_CHECK_TIMEOUT_S = 600
ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")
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


@dataclass(frozen=True)
class Source:
    """Where a run's units of work come from: commands that hand out the next
    unit of a tier, keep a claimed unit alive and give one back, with the
    pattern a unit's ID and each of its parameters must match. `env` names
    the variables of the service's environment these commands, and the
    pack's precondition, are given besides `PATH` and `TMPDIR`."""
    next: list[str]
    beat: list[str]
    release: list[str]
    beat_interval_s: int
    timeout_s: int
    id: re.Pattern
    params: dict[str, re.Pattern]
    reasons: tuple[str, ...]
    env: tuple[str, ...] = ()

    def id_problem(self, unit_id: Any) -> str | None:
        """Why a unit's ID does not conform (it must be a string matching `id`
        in full); None when it conforms."""
        if isinstance(unit_id, str) and self.id.fullmatch(unit_id):
            return None
        return f"unit id {unit_id!r} does not match the pattern {self.id.pattern!r}"

    def problems(self, unit_id: str, params: dict[str, Any]) -> list[str]:
        """Why a unit does not conform: its ID must match `id` in full, and it
        must carry every declared parameter as a string matching in full. Empty
        when it conforms."""
        problem = self.id_problem(unit_id)
        problems = [problem] if problem else []
        for name, pattern in self.params.items():
            if name not in params:
                problems.append(f"unit parameter {name!r} is missing")
            elif not (isinstance(params[name], str) and pattern.fullmatch(params[name])):
                problems.append(f"unit parameter {name!r} does not match the pattern "
                                f"{pattern.pattern!r}")
        return problems


@dataclass(frozen=True)
class Publish:
    """The command that publishes an accepted result, its time limit, and the
    variables of the service's environment it is given besides `PATH` and
    `TMPDIR` (`env`). The command may be run again for a result it already
    published (after a timeout, a crash, or a publication the service could
    not record), so it first looks for what it already published for the
    unit and reports that reference instead of publishing again (see
    arf.publish)."""
    command: list[str]
    timeout_s: int
    env: tuple[str, ...] = ()


@dataclass(frozen=True)
class Workspace:
    """A directory kept inside the project: its path relative to the project
    directory and, optionally, the command that names its revision. The
    manifest check is on the path's text only; whether the resolved path stays
    inside the project through symbolic links is checked where it is resolved."""
    path: str
    revision: list[str] | None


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
        source = manifest.get("source")
        self.source: Source | None = None if source is None else Source(
            list(source["next"]), list(source["beat"]), list(source["release"]),
            source.get("beat_interval_s", DEFAULT_BEAT_INTERVAL_S),
            source.get("timeout_s", DEFAULT_SOURCE_TIMEOUT_S),
            re.compile(source["id"]),
            {k: re.compile(v) for k, v in source.get("params", {}).items()},
            tuple(source.get("reasons", ())), tuple(source.get("env", ())))
        # The names the source's commands and the precondition are given.
        self.source_env: tuple[str, ...] = () if self.source is None else self.source.env
        self._source_params: dict[str, dict[str, Any]] = {
            tier: dict(table["source"]) for tier, table in manifest.get("tiers", {}).items()
            if "source" in table}
        self.standing_acceptance: bool = manifest.get("acceptance", {}).get("standing", False)
        publish = manifest.get("publish")
        self.publish: Publish | None = None if publish is None else Publish(
            list(publish["command"]), publish.get("timeout_s", DEFAULT_PUBLISH_TIMEOUT_S),
            tuple(publish.get("env", ())))
        workspace = manifest.get("workspace")
        self.workspace: Workspace | None = None if workspace is None else Workspace(
            workspace["path"],
            list(workspace["revision"]) if "revision" in workspace else None)
        precondition = manifest.get("precondition")
        self.precondition: list[str] | None = (
            None if precondition is None else list(precondition["command"]))
        self.check_timeout: float = float(checker.get("timeout_s", DEFAULT_CHECK_TIMEOUT_S))
        self.check_env: tuple[str, ...] = tuple(checker.get("env", ()))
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

    def sourced(self, tier: str) -> bool:
        """Whether the tier's instances come from the source."""
        return tier in self._source_params

    def source_params(self, tier: str) -> dict[str, Any]:
        """The parameters a sourced tier gives the source's `next` command;
        empty for a tier with instances of its own."""
        return dict(self._source_params.get(tier, {}))

    def fill_command(self, template: list[str], **values: Any) -> list[str]:
        """`template` with its placeholders filled; `{pack}` is the pack's
        directory unless given. A placeholder with no value is a ValueError."""
        values = {"pack": self.root, **values}
        lacking = sorted(placeholders(template) - set(values))
        if lacking:
            raise ValueError("no value for placeholder " + ", ".join(f"{{{n}}}" for n in lacking))
        return fill(template, values)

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
        return command_problems(command, instances, heldout=self.heldout is not None,
                                source_params=set(self.source.params) if self.source else set(),
                                workspace=self.workspace is not None)

    # ---- command lines ------------------------------------------------
    def check_argv(self, instance_id: str, candidate: Path, command: list[str] | None = None,
                   checker: Path | None = None, heldout: Path | None = None,
                   workspace: Path | None = None,
                   params: Mapping[str, Any] | None = None) -> list[str]:
        """The checker's argv for one instance and candidate file. `command` and
        `checker` replace the manifest's template and checker file, for a
        checker held outside the pack. `heldout` fills `{heldout}` and
        `workspace` fills `{workspace}`. `params` are the instance's
        parameters, for an instance the pack does not list (a unit taken from
        its source); without them they are the listed instance's."""
        own = self.instance(instance_id).params if params is None else params
        values = {**own, "candidate": candidate,
                  "checker": checker or self.checker_path, "pack": self.root}
        if heldout is not None:
            values["heldout"] = heldout
        if workspace is not None:
            values["workspace"] = workspace
        return fill(command or self.command, values)

    def selftest_argv(self, command: list[str] | None = None,
                      checker: Path | None = None) -> list[str]:
        """The command the self-test runs: the template up to and including
        `{checker}`. Each fixture case supplies the remaining arguments."""
        template = command or self.command
        end = next(i for i, part in enumerate(template) if "{checker}" in part) + 1
        return fill(template[:end], {"checker": checker or self.checker_path, "pack": self.root})

    def reproduce_argv(self, candidate: Path, trace: Path,
                       checker: Path | None = None,
                       workspace: Path | None = None) -> list[str] | None:
        """The reproduce command's argv. `checker` replaces the manifest's
        checker file, for a checker held outside the pack; `workspace` fills
        `{workspace}`."""
        if self.reproduce is None:
            return None
        values = {"candidate": candidate, "trace": trace,
                  "checker": checker or self.checker_path, "pack": self.root}
        if workspace is not None:
            values["workspace"] = workspace
        return fill(self.reproduce, values)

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
                     heldout: bool = False,
                     source_params: set[str] = frozenset(),
                     workspace: bool = False) -> list[str]:
    """Faults in a checker command template, given the instances it must serve.
    `heldout` says whether the pack has a [heldout] table, which `{heldout}`
    needs. `source_params` names the parameters a source's units carry, which
    the command may use besides the instances' own. `workspace` says whether
    the pack has a [workspace] table, which `{workspace}` needs."""
    if not _is_argv(command):
        return ["command must be a non-empty list of strings"]
    problems = []
    names = placeholders(command)
    for required in ("checker", "candidate"):
        if required not in names:
            problems.append(f"command does not use {{{required}}}")
    if "heldout" in names and not heldout:
        problems.append("command placeholder {heldout} needs a [heldout] table")
    if "workspace" in names and not workspace:
        problems.append("command placeholder {workspace} needs a [workspace] table")
    for name in sorted(names - CHECK_BUILTINS - {"heldout", "workspace"} - set(source_params)):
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


def _positive_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _pattern_problem(where: str, value: Any) -> str | None:
    if not isinstance(value, str):
        return f"{where} must be a pattern string"
    try:
        re.compile(value)
    except re.error as exc:
        return f"{where} is not a valid pattern: {exc}"
    return None


def _template_problems(where: str, template: Any, allowed: set[str]) -> list[str]:
    if not _is_argv(template):
        return [f"{where} must be a non-empty list of strings"]
    return [f"{where} placeholder {{{name}}} is not known here"
            for name in sorted(placeholders(template) - allowed)]


def _source_problems(m: dict[str, Any], tiers: dict[str, Any]) -> list[str]:
    """Faults in the tables that declare a source of units, a standing
    acceptance, a publish step, a workspace and a precondition. The `next`
    command may use only the keys every sourced tier gives, so that no tier is
    left short of a value."""
    problems: list[str] = []
    templates: list[Any] = []
    source = m.get("source")
    if isinstance(source, dict):
        sourced = [t["source"] for t in tiers.values()
                   if isinstance(t, dict) and isinstance(t.get("source"), dict)]
        own = set.intersection(*(set(s) for s in sourced)) if sourced else set()
        for key, builtins in (("next", SOURCE_NEXT_BUILTINS | own),
                              ("beat", SOURCE_BEAT_BUILTINS),
                              ("release", SOURCE_RELEASE_BUILTINS)):
            if key not in source:
                problems.append(f"[source] is missing {key}")
                continue
            problems += _template_problems(f"[source] {key}", source[key], builtins)
            templates.append(source[key])
        if "id" not in source:
            problems.append("[source] is missing id")
        else:
            problem = _pattern_problem("[source] id", source["id"])
            if problem:
                problems.append(problem)
        params = source.get("params", {})
        if not isinstance(params, dict):
            problems.append("[source.params] must be a table")
        else:
            for name in sorted(RESERVED_PARAMS & set(params)):
                problems.append(f"[source.params] {name!r} is the name of a placeholder the "
                                "framework fills")
            for name, pattern in params.items():
                problem = _pattern_problem(f"[source.params] {name}", pattern)
                if problem:
                    problems.append(problem)
        for key in ("beat_interval_s", "timeout_s"):
            if key in source and not _positive_int(source[key]):
                problems.append(f"[source] {key} must be a positive integer")
        reasons = source.get("reasons", [])
        if not (isinstance(reasons, list) and all(isinstance(r, str) and r for r in reasons)):
            problems.append("[source] reasons must be a list of strings")
        problems += _env_problems("[source] env", source.get("env", []))

    if "acceptance" in m:
        acceptance = m["acceptance"]
        if not isinstance(acceptance, dict):
            problems.append("[acceptance] must be a table")
        elif not isinstance(acceptance.get("standing", False), bool):
            problems.append("[acceptance] standing must be true or false")

    if "publish" in m:
        publish = m["publish"]
        if not isinstance(publish, dict):
            problems.append("[publish] must be a table")
        else:
            if "command" not in publish:
                problems.append("[publish] is missing command")
            else:
                problems += _template_problems("[publish] command", publish["command"],
                                               PUBLISH_BUILTINS)
                templates.append(publish["command"])
            if "timeout_s" in publish and not _positive_int(publish["timeout_s"]):
                problems.append("[publish] timeout_s must be a positive integer")
            problems += _env_problems("[publish] env", publish.get("env", []))

    workspace = m.get("workspace")
    if "workspace" in m:
        if not isinstance(workspace, dict):
            problems.append("[workspace] must be a table")
        else:
            path = workspace.get("path")
            if not isinstance(path, str) or not path:
                problems.append("[workspace] is missing path")
            elif (PurePosixPath(path).is_absolute() or ".." in PurePosixPath(path).parts
                  or not PurePosixPath(path).parts):
                problems.append("[workspace] path must be relative, inside the project and "
                                "not the project directory itself")
            if "revision" in workspace:
                problems += _template_problems("[workspace] revision", workspace["revision"],
                                               WORKSPACE_BUILTINS)
                templates.append(workspace["revision"])

    if "precondition" in m:
        precondition = m["precondition"]
        if not isinstance(precondition, dict) or "command" not in precondition:
            problems.append("[precondition] is missing command")
        else:
            problems += _template_problems("[precondition] command", precondition["command"],
                                           WORKSPACE_BUILTINS)
            templates.append(precondition["command"])

    if not isinstance(workspace, dict) and any(
            "workspace" in placeholders(t) for t in templates if _is_argv(t)):
        problems.append("a command uses {workspace}, which needs a [workspace] table")
    return problems


def _env_problems(where: str, env: Any) -> list[str]:
    """Faults in a table's `env`: a list of plain variable names."""
    if isinstance(env, list) and all(isinstance(n, str) and ENV_NAME.match(n) for n in env):
        return []
    return [f"{where} must be a list of plain variable names"]


def _checker_run_problems(checker: dict[str, Any]) -> list[str]:
    problems = []
    if "timeout_s" in checker and not _positive_int(checker["timeout_s"]):
        problems.append("[checker] timeout_s must be a positive integer")
    return problems + _env_problems("[checker] env", checker.get("env", []))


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
        if isinstance(table, dict) and "source" in table:
            if not isinstance(table["source"], dict):
                problems.append(f"[tiers.{tier}] source must be a table")
            elif RESERVED_PARAMS & set(table["source"]):
                for key in sorted(RESERVED_PARAMS & set(table["source"])):
                    problems.append(f"[tiers.{tier}] source key {key!r} is the name of a "
                                    "placeholder the framework fills")
            elif entries is not None:
                problems.append(f"[tiers.{tier}] has both a source and instances")
            elif not isinstance(m.get("source"), dict):
                problems.append(f"[tiers.{tier}] has a source but there is no [source] table")
            continue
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
    source = m.get("source")
    if "source" in m and not isinstance(source, dict):
        problems.append("[source] must be a table")
    source_params = source.get("params") if isinstance(source, dict) else None
    if "command" in checker:
        problems += [f"[checker] {p}" for p in command_problems(
            checker["command"], instances, heldout=isinstance(m.get("heldout"), dict),
            workspace=isinstance(m.get("workspace"), dict),
            source_params=set(source_params) if isinstance(source_params, dict) else set())]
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
            for name in sorted(placeholders(review["reproduce"])
                              - REPRODUCE_BUILTINS - {"workspace"}):
                problems.append(f"[review] reproduce placeholder {{{name}}} is not known")
            if ("workspace" in placeholders(review["reproduce"])
                    and not isinstance(m.get("workspace"), dict)):
                problems.append("[review] reproduce placeholder {workspace} "
                                "needs a [workspace] table")

    problems += _source_problems(m, tiers)
    problems += _checker_run_problems(checker)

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
