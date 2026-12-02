"""A demo project for the UI's tests, and for looking at the UI by hand:

    uv run --project server python server/tests/ui/make_demo.py <dir> [file|cyoda]
"""
import os
import shutil
import sys
from pathlib import Path

if __name__ == "__main__":  # helpers.py is in the directory above, as under pytest
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from arf.project import Project
from helpers import COORD, OWNER, W1, author_and_freeze, review_run, toy_run, work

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


def make_demo(root: Path, store: str = "file") -> dict:
    """Build a project at `root` on `store` holding three runs: `ended`, `review`
    (open, with reviews and a defect) and `open` (one attempt ready to accept).
    No process is left running."""
    root = Path(root)
    shutil.copytree(TOY_PACK, root / "packs" / "toy-pack")
    chosen = os.environ.get("ARF_STORE")
    os.environ["ARF_STORE"] = store
    try:
        project = Project(root)
        try:
            svc = project.open()
            ended = toy_run(svc)
            review = review_run(svc)
            open_run, _ = verified_run(svc)
        finally:
            project.close()
    finally:
        if chosen is None:
            del os.environ["ARF_STORE"]
        else:
            os.environ["ARF_STORE"] = chosen
    return {"ended": ended, "review": review, "open": open_run}


if __name__ == "__main__":
    if not 2 <= len(sys.argv) <= 3:
        sys.exit("usage: make_demo.py <dir> [file|cyoda]")
    print(make_demo(Path(sys.argv[1]), *sys.argv[2:3]))
