"""A demo project for the UI's tests, and for looking at the UI by hand:

    uv run --project server python server/tests/ui/make_demo.py [--hidden] [--two-packs] <dir> [file|cyoda]
"""
import os
import shutil
import sys
from pathlib import Path

if __name__ == "__main__":  # helpers.py is in the directory above, as under pytest
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from arf.project import Project
from helpers import (COORD, OWNER, W1, add_pack, author_and_freeze, decided, review_run, toy_run,
                     work)

TOY_PACK = Path(__file__).resolve().parents[1] / "fixtures" / "toy-pack"


def verified_run(svc):
    """An open run on the toy pack's smoke tier with one attempt verified and
    not yet accepted. Return the run's ID and the attempt's ID."""
    run = svc.start_run(OWNER, "toy-pack", "smoke", "checkpoint",
                        {"question": "Shall I start the run?", "answer": "Yes, start the run."})
    author_and_freeze(svc, run)
    attempt = work(svc, run, "i1", W1, b"7")
    assert svc.request_check(COORD, attempt)["state"] == "verified"
    return run["run_id"], attempt


def hidden_run(svc):
    """An ended run on the toy pack's smoke tier, its one attempt verified,
    that the owner has hidden. Return the run's ID."""
    run_id, _ = verified_run(svc)
    svc.end_run(OWNER, run_id, decided("end the run"))
    svc.set_hidden(OWNER, run_id, True, decided("hide the run"))
    return run_id


def make_demo(root: Path, store: str = "file", hidden: bool = False,
              two_packs: bool = False) -> dict:
    """Build a project at `root` on `store` holding three runs: `ended`, `review`
    (open, with reviews and a defect) and `open` (one attempt ready to accept);
    with `hidden`, a fourth, `hidden`: an ended run the owner has hidden; with
    `two_packs`, a second pack, `other-pack`, and `other`: a run of it like
    `review`. No process is left running."""
    root = Path(root)
    shutil.copytree(TOY_PACK, root / "packs" / "toy-pack")
    chosen = os.environ.get("ARF_STORE")
    os.environ["ARF_STORE"] = store
    try:
        project = Project(root)
        try:
            svc = project.open()
            ended = toy_run(svc)
            hidden_id = hidden_run(svc) if hidden else None
            review = review_run(svc)
            open_run, _ = verified_run(svc)
            if two_packs:
                add_pack(svc, root / "packs", "other-pack")
                other = review_run(svc, "other-pack")
        finally:
            project.close()
    finally:
        if chosen is None:
            del os.environ["ARF_STORE"]
        else:
            os.environ["ARF_STORE"] = chosen
    runs = {"ended": ended, "review": review, "open": open_run}
    if hidden:
        runs["hidden"] = hidden_id
    if two_packs:
        runs["other"] = other
    return runs


if __name__ == "__main__":
    args = sys.argv[1:]
    flags = {"--hidden", "--two-packs"}
    given = flags & set(args)
    args = [a for a in args if a not in flags]
    if not 1 <= len(args) <= 2:
        sys.exit("usage: make_demo.py [--hidden] [--two-packs] <dir> [file|cyoda]")
    print(make_demo(Path(args[0]), *args[1:2], hidden="--hidden" in given,
                    two_packs="--two-packs" in given))
