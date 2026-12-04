"""A pack's precondition runs before a run starts, and a workspace stays inside the project."""
import pytest

from arf.ledger import GuardError
from arf.ledger.interface import KINDS

from helpers import OWNER, decided


def workspace(svc):
    return svc.project_dir / "workspace" / "desk"


def nothing_recorded(svc):
    return all(svc.ledger.query(kind) == [] for kind in KINDS)


def test_a_failing_precondition_refuses_the_start_and_records_nothing(svc_desk):
    (workspace(svc_desk) / "broken").write_text("")
    with pytest.raises(GuardError, match="precondition.*desk-pack.*the workspace is broken"):
        svc_desk.start_run(OWNER, "desk-pack", "plain", "autonomous", decided())
    assert nothing_recorded(svc_desk)


def test_a_precondition_that_answers_no_object_refuses_the_start(svc_desk):
    (workspace(svc_desk) / "garbage").write_text("")
    with pytest.raises(GuardError, match="precondition.*one JSON object.*not json"):
        svc_desk.start_run(OWNER, "desk-pack", "plain", "autonomous", decided())
    assert nothing_recorded(svc_desk)


def test_a_passing_precondition_is_recorded_with_the_run(svc_desk):
    started = svc_desk.start_run(OWNER, "desk-pack", "plain", "autonomous", decided())
    run = svc_desk.ledger.get("Run", started["run_id"])
    assert run["precondition"] == {"ok": True, "workspace": str(workspace(svc_desk).resolve())}


def test_a_pack_without_a_precondition_records_none(svc):
    started = svc.start_run(OWNER, "toy-pack", "smoke", "autonomous", decided())
    assert "precondition" not in svc.ledger.get("Run", started["run_id"])


def test_the_workspace_is_under_the_project_directory(svc_desk, svc):
    assert svc_desk.workspace_of(svc_desk.pack("desk-pack")) == workspace(svc_desk).resolve()
    assert svc.workspace_of(svc.pack("toy-pack")) is None


def test_a_workspace_that_leaves_the_project_through_a_link_is_refused(svc_desk, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (workspace(svc_desk).parent / "desk").rename(tmp_path / "moved")
    (workspace(svc_desk)).symlink_to(outside)
    pack = svc_desk.pack("desk-pack")
    with pytest.raises(GuardError, match=r"workspace/desk.*outside the project directory"):
        svc_desk.workspace_of(pack)
    with pytest.raises(GuardError, match="outside the project directory"):
        svc_desk.start_run(OWNER, "desk-pack", "plain", "autonomous", decided())
    assert nothing_recorded(svc_desk)


def test_a_link_in_a_parent_of_the_workspace_is_refused_too(svc_desk, tmp_path):
    outside = tmp_path / "outside"
    (outside / "desk").mkdir(parents=True)
    parent = workspace(svc_desk).parent
    (parent / "desk" / "REVISION").unlink()
    (parent / "desk").rmdir()
    parent.rmdir()
    parent.symlink_to(outside)
    with pytest.raises(GuardError, match="outside the project directory"):
        svc_desk.workspace_of(svc_desk.pack("desk-pack"))
