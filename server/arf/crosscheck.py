"""Cross-check two independently written checkers.

Both drafts run on every fixture case and on any extra case directories. A
case where their exit codes or compared output keys differ is reported for the
human owner to resolve before either draft is frozen.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from . import sandbox
from .pack import Pack
from .selftest import case_dirs, run_program


@dataclass(frozen=True)
class Disagreement:
    case: str
    a: dict
    b: dict


def _compared_keys(case_dir: Path, a: dict | None, b: dict | None) -> list[str]:
    """The keys the case's expected.json lists, or every key either draft
    printed when the case has no expected output."""
    expected = case_dir / "expected.json"
    if expected.is_file():
        return list(json.loads(expected.read_text(encoding="utf-8")))
    return sorted(set(a or {}) | set(b or {}))


def cross_check(pack: Pack, draft_a: Path, draft_b: Path, extra_cases: Sequence[Path] = (),
                command_a: list[str] | None = None, command_b: list[str] | None = None,
                timeout: float = 60.0, hidden: Sequence[Path] = (),
                exec_path: Sequence[str] = sandbox.DEFAULT_EXEC_PATH) -> list[Disagreement]:
    """Run both drafts on every fixture case and every extra case directory,
    each in an empty directory with a minimal environment inside the execution
    sandbox, where they cannot read under `hidden` except the pack, the case
    and the draft, and find their programs on the directories of `exec_path`.
    `command_a` and `command_b` are the drafts' own command templates; the
    pack's template is used when they are omitted."""
    argv_a = pack.selftest_argv(command_a, checker=Path(draft_a).resolve())
    argv_b = pack.selftest_argv(command_b, checker=Path(draft_b).resolve())
    found = []
    for case in [*case_dirs(pack.fixtures_path), *map(Path, extra_cases)]:
        exit_a, out_a, problems_a = run_program(case, argv_a, timeout, isolated=True,
                                                hidden=hidden, readable=[pack.root, draft_a],
                                                exec_path=exec_path)
        exit_b, out_b, problems_b = run_program(case, argv_b, timeout, isolated=True,
                                                hidden=hidden, readable=[pack.root, draft_b],
                                                exec_path=exec_path)
        keys = _compared_keys(case, out_a, out_b)
        same = (exit_a == exit_b and (out_a is None) == (out_b is None)
                and all((out_a or {}).get(k) == (out_b or {}).get(k)
                        and (k in (out_a or {})) == (k in (out_b or {})) for k in keys))
        if not same:
            found.append(Disagreement(
                case.name,
                {"exit_code": exit_a, "output": out_a, "problems": problems_a},
                {"exit_code": exit_b, "output": out_b, "problems": problems_b}))
    return found
