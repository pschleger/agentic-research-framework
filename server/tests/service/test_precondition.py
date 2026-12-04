"""A pack's precondition runs before a run starts, and on the coordinator's
request; a workspace stays inside the project."""
import json
import threading

import pytest

from arf.ledger import GuardError
from arf.ledger.interface import KINDS

from helpers import COORD, OWNER, decided, waited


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


def test_run_state_gives_the_precondition_recorded_at_the_start(svc_desk):
    started = svc_desk.start_run(OWNER, "desk-pack", "plain", "autonomous", decided())
    state = svc_desk.run_state(COORD, started["run_id"])
    assert state["precondition"] == {"ok": True,
                                     "workspace": str(workspace(svc_desk).resolve())}


def test_a_pack_without_a_precondition_records_none(svc):
    started = svc.start_run(OWNER, "toy-pack", "smoke", "autonomous", decided())
    assert "precondition" not in svc.ledger.get("Run", started["run_id"])
    assert "precondition" not in svc.run_state(COORD, started["run_id"])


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


def test_check_setup_answers_what_the_precondition_reports_and_records_nothing(svc_desk):
    answer = {"ok": True, "workspace": str(workspace(svc_desk).resolve())}
    out = svc_desk.check_setup(COORD, "desk-pack")
    assert out == {"pack": "desk-pack", "ok": True, "answer": answer, "output": json.dumps(answer) + "\n"}
    assert svc_desk.check_setup(COORD, "desk-pack", "solid")["ok"] is True
    with pytest.raises(GuardError, match="no tier 'nope'"):
        svc_desk.check_setup(COORD, "desk-pack", "nope")
    assert nothing_recorded(svc_desk)


def test_check_setup_says_why_a_precondition_is_not_met(svc_desk):
    (workspace(svc_desk) / "broken").write_text("")
    out = svc_desk.check_setup(COORD, "desk-pack")
    assert (out["ok"], out["answer"]) == (False, {"ok": False, "why": "the workspace is broken"})
    assert "the workspace is broken" in out["output"]
    (workspace(svc_desk) / "broken").unlink()
    (workspace(svc_desk) / "garbage").write_text("")
    out = svc_desk.check_setup(COORD, "desk-pack")
    assert (out["ok"], out["answer"], out["output"]) == (False, None, "not json\n")
    assert nothing_recorded(svc_desk)


def test_check_setup_on_a_pack_without_a_precondition(svc):
    assert svc.check_setup(COORD, "toy-pack") == {
        "pack": "toy-pack", "ok": True, "answer": None, "output": ""}
    with pytest.raises(GuardError, match="not a tool for role 'human_owner'"):
        svc.check_setup(OWNER, "toy-pack")


def held_precondition(svc, call):
    """Run `call` in a thread while the stand-in's precondition waits; return
    the thread and its answers once the precondition has started."""
    ws = workspace(svc)
    (ws / "env-precondition.json").unlink(missing_ok=True)
    (ws / "hold").write_text("")
    answers = []
    thread = threading.Thread(target=lambda: answers.append(call()))
    thread.start()
    assert waited(lambda: (ws / "env-precondition.json").exists()), "it did not start"
    return thread, answers


def answers_meanwhile(svc):
    """Whether another call is answered while the precondition waits."""
    other = threading.Thread(target=lambda: svc.query(COORD, "Run", ["state"]))
    other.start()
    other.join(10)
    return not other.is_alive()


@pytest.mark.parametrize("call", [
    lambda svc: svc.check_setup(COORD, "desk-pack"),
    lambda svc: svc.start_run(OWNER, "desk-pack", "plain", "autonomous", decided()),
])
def test_a_slow_precondition_does_not_hold_other_calls(svc_desk, call):
    thread, answers = held_precondition(svc_desk, lambda: call(svc_desk))
    try:
        assert answers_meanwhile(svc_desk)
    finally:
        (workspace(svc_desk) / "go").write_text("")
        thread.join(20)
    assert answers and (answers[0].get("ok") is True or "run_id" in answers[0])


def test_a_start_is_refused_when_the_pack_changes_while_its_precondition_runs(svc_desk):
    failed = []

    def start():
        try:
            return svc_desk.start_run(OWNER, "desk-pack", "plain", "autonomous", decided())
        except GuardError as exc:
            failed.append(str(exc))
    thread, answers = held_precondition(svc_desk, start)
    manifest = svc_desk.project_dir / "packs" / "desk-pack" / "pack.toml"
    manifest.write_text(manifest.read_text() + "\n# changed\n")
    (workspace(svc_desk) / "go").write_text("")
    thread.join(20)
    assert failed and "changed while its precondition ran" in failed[0]
    assert nothing_recorded(svc_desk)
