"""A demo project for the UI's tests, and for looking at the UI by hand:

    uv run --project server python server/tests/ui/make_demo.py [--hidden] [--two-packs] [--units] <dir> [file|cyoda]
"""
import os
import shutil
import sys
from pathlib import Path

if __name__ == "__main__":  # helpers.py is in the directory above, as under pytest
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from arf import units as source
from arf.project import Project
from helpers import (COORD, OWNER, W1, add_pack, author_and_freeze, decided, desk_says,
                     install_desk, proved, review_run, standing_run, take, toy_run, work)

TOY_PACK = Path(__file__).resolve().parents[1] / "fixtures" / "toy-pack"

# What the demo's sourced runs are told by their source.
PUBLISHED = "https://example.invalid/open-research/proofs/pull/1729"
HANDED_BACK = "too_hard"
WITHDRAWN = "solved elsewhere: the statement was settled by another prover"
LAPSED = "the desk is full; the lease was not renewed"
STOPPED = "the desk is closed for maintenance"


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


def beaten(svc, run_id, lease, reason):
    """Beat the unit the run holds, its source answering `lease` with `reason`."""
    desk_says(svc, beat=[{"print": {"lease": lease, "reason": reason}}])
    source.beat(svc, source.held(svc.ledger, run_id))


def units_run(svc):
    """An open run on the desk pack's sourced tier, under the owner's standing
    acceptance, with one unit in each state: `u-1` published (its result
    accepted and its reference an https address), `u-2` handed back, `u-3`
    withdrawn, `u-4` lapsed and `u-5` held, with an attempt open on it.
    Return the run's ID and the open attempt's ID."""
    run = standing_run(svc)
    run_id = run["run_id"]
    _, checked = proved(svc, run, "u-1", b"7", publish=[
        {"print": {"reference": PUBLISHED, "detail": "opened the pull request"}}])
    assert checked["state"] == "accepted"
    take(svc, run, "u-2", n="12")
    svc.release_unit(COORD, run_id, "u-2", HANDED_BACK)
    take(svc, run, "u-3", n="9")
    beaten(svc, run_id, "withdrawn", WITHDRAWN)
    take(svc, run, "u-4", n="11", lease={"id": "lease-u-4", "expires_at": "2020-01-01T00:00:00Z"})
    beaten(svc, run_id, "not_renewed", LAPSED)
    take(svc, run, "u-5", n="14")
    attempt = svc.open_attempt(COORD, run_id, "u-5", "direct", "Prove it.")
    svc.my_brief(W1, attempt)
    return run_id, attempt


def stopped_run(svc):
    """A run on the desk pack's sourced tier whose source said to stop while
    it held its one unit, `u-6`, which is withdrawn; the owner then ended it.
    Return its ID."""
    run = standing_run(svc)
    take(svc, run, "u-6", n="15")
    beaten(svc, run["run_id"], "stop", STOPPED)
    svc.end_run(OWNER, run["run_id"], decided("end the run"))
    return run["run_id"]


def make_demo(root: Path, store: str = "file", hidden: bool = False,
              two_packs: bool = False, units: bool = False) -> dict:
    """Build a project at `root` on `store` holding three runs: `ended`, `review`
    (open, with reviews and a defect) and `open` (one attempt ready to accept);
    with `hidden`, a fourth, `hidden`: an ended run the owner has hidden; with
    `two_packs`, a second pack, `other-pack`, and `other`: a run of it like
    `review`; with `units`, the desk pack and two runs of it that take their
    units from its source: `units` (open, see `units_run`) and `stopped`
    (ended, see `stopped_run`). No process is left running."""
    root = Path(root)
    shutil.copytree(TOY_PACK, root / "packs" / "toy-pack")
    if units:
        install_desk(root / "packs")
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
            if units:
                svc.packs.register(root / "packs" / "desk-pack")
                sourced, _ = units_run(svc)
                stopped = stopped_run(svc)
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
    if units:
        runs["units"], runs["stopped"] = sourced, stopped
    return runs


if __name__ == "__main__":
    args = sys.argv[1:]
    flags = {"--hidden", "--two-packs", "--units"}
    given = flags & set(args)
    args = [a for a in args if a not in flags]
    if not 1 <= len(args) <= 2:
        sys.exit("usage: make_demo.py [--hidden] [--two-packs] [--units] <dir> [file|cyoda]")
    print(make_demo(Path(args[0]), *args[1:2], hidden="--hidden" in given,
                    two_packs="--two-packs" in given, units="--units" in given))
