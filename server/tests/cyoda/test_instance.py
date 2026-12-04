"""(C) A local cyoda-go instance under JWT auth, and the client the ledger uses."""
import base64
import fcntl
import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

import pytest

from arf.cyoda.client import CyodaClient, CyodaError
from arf.cyoda.instance import DEFINITIONS, MODELS, CyodaInstance
from arf.cyoda.process import boot_id, process_info
from arf.ledger import guards
from arf.ledger.interface import ATTEMPT_STATES, KINDS, TARGET_STATES
import arf.cyoda.instance as instance_module
from arf.cyoda.instance import _in_use
from helpers import cyoda_audit, delete_message, free_ports, needs_cyoda

pytestmark = needs_cyoda


def attempt(ledger_id="attempt-000001", state="open", **record):
    return {"ledger_id": ledger_id, "kind": "Attempt", "state": state,
            "record": json.dumps({"id": ledger_id, **record}, sort_keys=True)}


def unauthenticated(method, url, body=None):
    request = urllib.request.Request(url, method=method, data=body,
                                     headers={"Content-Type": "application/json"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request) as response:
            return response.status
    except urllib.error.HTTPError as exc:
        return exc.code


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def expired_copy(token: str, signing_key) -> str:
    """The same token, expired an hour ago and signed again with the
    instance's own key, so the only thing wrong with it is its age."""
    header, payload, _ = token.split(".")
    claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    claims.update(iat=int(time.time()) - 3900, exp=int(time.time()) - 3600)
    signed = f"{header}.{b64url(json.dumps(claims).encode())}"
    signature = subprocess.run(["openssl", "dgst", "-sha256", "-sign", str(signing_key)],
                               input=signed.encode(), capture_output=True, check=True).stdout
    return f"{signed}.{b64url(signature)}"


def pairs(workflow):
    return {(state, t["next"]) for state, definition in workflow["states"].items()
            for t in definition.get("transitions", [])}


def test_provision_is_idempotent(cyoda):
    stored = cyoda.client_path.read_bytes()
    cyoda.provision()
    assert cyoda.client_path.read_bytes() == stored
    client = cyoda.client()
    run = client.create("Run", {"ledger_id": "run-000001", "kind": "Run", "record": "{}"})
    assert client.get(run)["data"]["ledger_id"] == "run-000001"
    # Again after a restart, on the same database.
    cyoda.stop()
    assert not cyoda.running()
    cyoda.provision()
    assert cyoda.client_path.read_bytes() == stored
    assert cyoda.client().get(run)["data"]["ledger_id"] == "run-000001"


def test_provision_without_stored_secret_resets_it(cyoda):
    old = json.loads(cyoda.client_path.read_text())
    cyoda.client_path.unlink()
    cyoda.provision()
    new = json.loads(cyoda.client_path.read_text())
    assert new["client_id"] == old["client_id"] and new["client_secret"] != old["client_secret"]
    assert cyoda.client().list("Checker") is not None
    stale = CyodaClient(cyoda.base_url, cyoda.tenant, old["client_id"], old["client_secret"])
    with pytest.raises(CyodaError) as refused:
        stale.list("Checker")
    assert refused.value.status == 401


def test_unauthenticated_request_is_refused(cyoda):
    assert unauthenticated("GET", f"{cyoda.base_url}/entity/Attempt/1") == 401
    assert unauthenticated("POST", f"{cyoda.base_url}/entity/JSON/Attempt/1",
                           json.dumps(attempt()).encode()) == 401


def test_create_get_update_and_transition(cyoda):
    client = cyoda.client()
    entity = client.create("Attempt", attempt())
    found = client.get(entity)
    assert found["meta"]["state"] == "open" and found["data"] == attempt()
    client.update(entity, attempt(claim="revised"))
    found = client.get(entity)
    assert found["meta"]["state"] == "open" and found["data"] == attempt(claim="revised")
    client.update(entity, attempt(state="candidate"), transition="to_candidate")
    found = client.get(entity)
    assert found["meta"]["state"] == "candidate" and found["data"] == attempt(state="candidate")
    made = [e["data"]["transition"] for e in cyoda_audit(client, entity)
            if e.get("eventType") == "TRANSITION_MAKE"]
    assert made == ["to_candidate"]


def test_transition_outside_the_graph_is_refused(cyoda):
    client = cyoda.client()
    entity = client.create("Attempt", attempt())
    with pytest.raises(CyodaError) as refused:
        client.update(entity, attempt(state="verified"), transition="to_verified")
    assert refused.value.status == 400
    assert client.get(entity)["meta"]["state"] == "open"


def test_workflow_graph_matches_the_guards(cyoda):
    workflow = json.loads((DEFINITIONS / "workflows" / "Attempt.json").read_text())
    assert pairs(workflow) == set(guards.TRANSITIONS)
    assert list(workflow["states"]) == list(ATTEMPT_STATES)
    assert workflow["initialState"] == "open"
    for definition in workflow["states"].values():
        for t in definition["transitions"]:
            assert t["name"] == f"to_{t['next']}" and t["manual"] is True
            assert t["criterion"] is None and t["processors"] == []
    stored = cyoda.client().request("GET", "/model/Attempt/1/workflow/export")
    assert [pairs(w) for w in stored["workflows"]] == [set(guards.TRANSITIONS)]


def test_target_workflow_moves_forward_only(cyoda):
    workflow = json.loads((DEFINITIONS / "workflows" / "Target.json").read_text())
    forward = {(a, b) for i, a in enumerate(TARGET_STATES) for b in TARGET_STATES[i + 1:]}
    assert pairs(workflow) == forward
    assert list(workflow["states"]) == list(TARGET_STATES)
    assert workflow["initialState"] == "proposed"
    client = cyoda.client()
    target = client.create("Target", {"ledger_id": "target-000001", "kind": "Target",
                                      "state": "proposed", "record": "{}"})
    assert client.get(target)["meta"]["state"] == "proposed"
    client.update(target, {"ledger_id": "target-000001", "kind": "Target",
                           "state": "active", "record": "{}"}, transition="to_active")
    assert client.get(target)["meta"]["state"] == "active"
    with pytest.raises(CyodaError):
        client.update(target, {"ledger_id": "target-000001", "kind": "Target",
                               "state": "checker_frozen", "record": "{}"},
                      transition="to_checker_frozen")


def test_every_kind_and_the_event_log_have_a_locked_model(cyoda):
    assert sorted(MODELS) == sorted(KINDS + ("Event",))
    stored = {m["modelName"]: m for m in cyoda.client().request("GET", "/model/")}
    for model in MODELS:
        assert stored[model]["currentState"] == "LOCKED" and stored[model]["modelVersion"] == 1


def test_record_round_trips_through_its_string_field(cyoda):
    record = {"id": "attempt-000002", "claim": "x" * 200_000,
              "notes": "quotes \" ' \\ newline\n tab\t nul \u0000 é 中文 🎉 lone \ud800",
              "nested": {"list": [1, 2.5, None, True, {"deeper": ["a", {"b": []}]}],
                         "key with spaces. $@": {}}}
    data = {"ledger_id": "attempt-000002", "kind": "Attempt", "state": "open",
            "record": json.dumps(record, sort_keys=True)}
    client = cyoda.client()
    entity = client.create("Attempt", data)
    stored = client.get(entity)["data"]
    assert stored == data
    assert json.loads(stored["record"]) == record
    event = {"seq": 7, "prev": "ab" * 32, "kind": "Attempt", "ledger_id": "attempt-000002",
             "record": json.dumps({"seq": 7, "data": record}, sort_keys=True)}
    assert client.get(client.create("Event", event))["data"] == event


def test_event_seq_is_a_unique_key(cyoda):
    client = cyoda.client()
    event = {"seq": 9001, "prev": "", "kind": "Run", "ledger_id": "run-000001", "record": "{}"}
    client.create("Event", event)
    with pytest.raises(CyodaError) as refused:
        client.create("Event", {**event, "record": "{\"another\": 1}"})
    assert (refused.value.status, refused.value.code) == (409, "UNIQUE_VIOLATION")
    cyoda.provision()  # still safe to run again once the model is locked


def test_token_is_renewed(cyoda):
    client = cyoda.client()
    entity = client.create("Message", {"ledger_id": "message-000001", "kind": "Message",
                                       "record": "{}"})
    expired = expired_copy(client._token, cyoda.signing_key_path)
    request = urllib.request.Request(f"{cyoda.base_url}/entity/{entity}",
                                     headers={"Authorization": f"Bearer {expired}"})
    with pytest.raises(urllib.error.HTTPError) as refused:
        urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request)
    assert refused.value.code == 401
    # A token the client still believes in is renewed on the 401.
    client._token, client._expires_at = expired, time.monotonic() + 3600
    assert client.get(entity)["data"]["ledger_id"] == "message-000001"
    assert client._token != expired
    # A token close to its expiry is renewed before it is used.
    current = client._token
    client._expires_at = time.monotonic() + 10
    client.get(entity)
    assert client._token != current


def test_edge_message_round_trips(cyoda):
    client = cyoda.client()
    payload = 'quotes " \\ newline\n' + "x" * 100_000
    message = client.create_message("arf.Event", payload, {"ledger_id": "event-1", "chunk": 0})
    stored = client.get_message(message)
    assert stored["content"] == payload
    assert stored["metaData"] == {"ledger_id": "event-1", "chunk": 0}
    delete_message(client, message)
    with pytest.raises(CyodaError) as missing:
        client.get_message(message)
    assert missing.value.status == 404


def test_an_entity_is_deleted(cyoda):
    client = cyoda.client()
    entity = client.create("Decision", {"ledger_id": "decision-000901", "kind": "Decision",
                                        "record": "{}"})
    assert client.delete(entity) is None
    with pytest.raises(CyodaError) as missing:
        client.get(entity)
    assert missing.value.status == 404


def seq_between(low, high):
    return {"type": "group", "operator": "AND", "conditions": [
        {"type": "simple", "jsonPath": "$.seq", "operatorType": "GREATER_OR_EQUAL", "value": low},
        {"type": "simple", "jsonPath": "$.seq", "operatorType": "LESS_OR_EQUAL", "value": high}]}


def test_entities_are_deleted_where_a_condition_holds(cyoda):
    client = cyoda.client()

    def event(seq):
        return {"seq": seq, "prev": "", "kind": "Run", "ledger_id": "run-000001",
                "record": json.dumps({"seq": seq})}

    for seq in range(9101, 9106):
        client.create("Event", event(seq))
    assert client.delete_where("Event", seq_between(9103, 9105)) == 3
    held = sorted(e["data"]["seq"] for e in client.list("Event")
                  if 9101 <= e["data"]["seq"] <= 9105)
    assert held == [9101, 9102]
    assert client.delete_where("Event", seq_between(9103, 9105)) == 0
    client.create("Event", event(9104))  # a seq a deletion freed is taken again


def test_messages_are_deleted_and_a_missing_one_is_no_error(cyoda):
    client = cyoda.client()
    made = [client.create_message("arf.Event", f"piece {n}", {"chunk": n}) for n in range(2)]
    delete_message(client, made[1])
    assert client.delete_messages(made + ["00000000-0000-1000-8000-000000000001"]) is None
    for message in made:
        with pytest.raises(CyodaError) as missing:
            client.get_message(message)
        assert missing.value.status == 404
    assert client.delete_messages([]) is None


def test_token_is_renewed_once_for_concurrent_callers(monkeypatch):
    """Threads that find no token wait for one renewal instead of each
    making their own."""
    client = CyodaClient("http://127.0.0.1:1/api", "arf", "id", "secret")
    renewals = []
    gate = threading.Barrier(8)

    def renew():
        renewals.append(threading.get_ident())
        time.sleep(0.2)
        client._token, client._expires_at = f"token-{len(renewals)}", time.monotonic() + 3600

    monkeypatch.setattr(client, "_renew", renew)

    def call():
        gate.wait()
        return client._bearer()

    threads = [threading.Thread(target=lambda: tokens.append(call())) for _ in range(8)]
    tokens = []
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(renewals) == 1 and tokens == ["token-1"] * 8


def test_list_returns_every_entity(cyoda):
    client = cyoda.client()
    assert CyodaClient.PAGE_SIZE < 250  # so the list spans several pages
    before = {e["meta"]["id"] for e in client.list("Usage")}
    created = {client.create("Usage", {"ledger_id": f"usage-{n:06d}", "kind": "Usage",
                                       "record": "{}"}) for n in range(250)}
    listed = [e["meta"]["id"] for e in client.list("Usage")]
    assert len(listed) == len(set(listed))
    assert set(listed) == before | created


def test_secret_files_are_private(cyoda):
    assert cyoda.signing_key_path.stat().st_mode & 0o777 == 0o600
    assert cyoda.client_path.stat().st_mode & 0o777 == 0o600
    assert cyoda.cyoda_dir.stat().st_mode & 0o777 == 0o700
    assert cyoda.log_path.is_file()


def test_instance_runs_on_its_own_ports(tmp_path, cyoda):
    """A second instance pointed at ports already in use refuses to start
    rather than talking to the instance that holds them."""
    other = CyodaInstance(tmp_path, cyoda.binary, http_port=cyoda.http_port,
                          grpc_port=cyoda.grpc_port, admin_port=cyoda.admin_port)
    with pytest.raises(RuntimeError, match="in use"):
        other.provision()
    other.stop()


def fresh_instance(data_dir):
    http_port, grpc_port, admin_port = free_ports(3)
    return CyodaInstance(data_dir, shutil.which("cyoda"), http_port=http_port,
                         grpc_port=grpc_port, admin_port=admin_port)


def ports_free(instance):
    return not any(_in_use(p) for p in (instance.http_port, instance.grpc_port,
                                         instance.admin_port))


def kill_recorded(instance):
    """Teardown: kill the recorded process if one is left, and only while it
    is still the process recorded."""
    record = instance._recorded()
    if record is not None:
        os.kill(record["pid"], signal.SIGKILL)


def start_orphan(data_dir, http_port, grpc_port, admin_port):
    """Provision an instance from another process that then exits without
    stopping it, and return its record."""
    starter = ("import shutil, sys; from arf.cyoda.instance import CyodaInstance; "
               "CyodaInstance(sys.argv[1], shutil.which('cyoda'), "
               "*map(int, sys.argv[2:])).provision()")
    subprocess.run([sys.executable, "-c", starter, str(data_dir), str(http_port),
                    str(grpc_port), str(admin_port)], check=True)
    return json.loads((data_dir / "cyoda" / "cyoda.pid").read_text())


def record_process(instance, process_id, **override):
    """Record `process_id` as the instance's process, on the instance's ports."""
    info = process_info(process_id)
    record = {"pid": process_id, "started": info.started, "path": info.path,
              "boot": boot_id(),
              "ports": [instance.http_port, instance.grpc_port, instance.admin_port]}
    instance.cyoda_dir.mkdir(parents=True, exist_ok=True)
    instance.pid_path.write_text(json.dumps({**record, **override}))


def test_failed_provision_stops_the_instance_it_started(tmp_path, monkeypatch):
    instance = fresh_instance(tmp_path)

    def refuse():
        raise RuntimeError("the client could not be created")

    monkeypatch.setattr(instance, "_provision_client", refuse)
    try:
        with pytest.raises(RuntimeError, match="client could not"):
            instance.provision()
        assert not instance.running() and ports_free(instance)
        assert not instance.pid_path.exists()
    finally:
        instance.stop()
        kill_recorded(instance)


def test_failed_provision_leaves_a_running_instance_running(cyoda, monkeypatch):
    def refuse():
        raise RuntimeError("the client could not be created")

    monkeypatch.setattr(cyoda, "_provision_client", refuse)
    with pytest.raises(RuntimeError):
        cyoda.provision()
    assert cyoda.running()


def test_instance_provisioned_without_a_unique_key_is_refused(tmp_path, monkeypatch):
    """A locked model cannot take a key, so an instance whose Event model
    lacks it is reported, with the directory to replace."""
    instance = fresh_instance(tmp_path)
    try:
        monkeypatch.setattr(instance_module, "UNIQUE_KEYS", {})
        instance.provision()
        monkeypatch.undo()
        with pytest.raises(RuntimeError) as refused:
            instance.provision()
        message = str(refused.value)
        assert "Event" in message and "$.seq" in message and str(instance.cyoda_dir) in message
    finally:
        instance.stop()
        kill_recorded(instance)


def test_start_takes_over_its_own_orphan(tmp_path):
    """An instance whose starter exited is recognised by its recorded process
    and used as it is, then stopped like any other."""
    instance = fresh_instance(tmp_path)
    try:
        start_orphan(tmp_path, instance.http_port, instance.grpc_port, instance.admin_port)
        assert not ports_free(instance)  # the orphan holds the ports
        instance.start()
        assert instance.running()
        instance.provision()
        entity = instance.client().create("Run", {"ledger_id": "run-000001", "kind": "Run",
                                                  "record": "{}"})
        assert instance.client().get(entity)["meta"]["id"] == entity
        instance.stop()
        assert not instance.running() and ports_free(instance)
        assert not instance.pid_path.exists()
    finally:
        instance.stop()
        kill_recorded(instance)


def test_stale_record_does_not_admit_a_foreign_listener(tmp_path, cyoda):
    """A recorded process that has exited says nothing about who holds the
    ports now: the ports in use are refused."""
    gone = subprocess.Popen(["true"])
    gone.wait()
    other = CyodaInstance(tmp_path, cyoda.binary, http_port=cyoda.http_port,
                          grpc_port=cyoda.grpc_port, admin_port=cyoda.admin_port)
    other.cyoda_dir.mkdir()
    other.pid_path.write_text(json.dumps({"pid": gone.pid, "started": 0.0, "path": "",
                                          "boot": ""}))
    with pytest.raises(RuntimeError, match="in use"):
        other.start()
    assert cyoda.running()


def test_recorded_instance_on_other_ports_is_not_adopted(tmp_path, cyoda):
    """The data directory's own instance runs on other ports, and another
    instance answers on the configured ones. Neither is used: the recorded
    process is stopped, and the ports in use are refused."""
    try:
        orphan = start_orphan(tmp_path, *free_ports(3))
        other = CyodaInstance(tmp_path, cyoda.binary, http_port=cyoda.http_port,
                              grpc_port=cyoda.grpc_port, admin_port=cyoda.admin_port)
        with pytest.raises(RuntimeError, match="in use"):
            other.start()
        assert not other.running()
        assert process_info(orphan["pid"]) is None
        assert cyoda.running()
    finally:
        kill_recorded(other)


def test_recorded_instance_on_other_ports_is_replaced(tmp_path):
    instance = fresh_instance(tmp_path)
    try:
        orphan = start_orphan(tmp_path, *free_ports(3))
        instance.start()
        assert process_info(orphan["pid"]) is None
        assert instance.running() and instance._process is not None
        assert json.loads(instance.pid_path.read_text())["pid"] == instance._process.pid
    finally:
        instance.stop()
        kill_recorded(instance)


def test_recorded_process_that_never_becomes_ready_is_replaced(tmp_path, monkeypatch):
    monkeypatch.setattr(instance_module, "READY_TIMEOUT_S", 3.0)
    instance = fresh_instance(tmp_path)
    hung = subprocess.Popen(["sleep", "60"])
    try:
        record_process(instance, hung.pid)
        instance.provision()
        assert hung.wait(timeout=10) is not None  # stopped
        assert instance.running() and instance._process is not None
    finally:
        hung.kill()
        hung.wait()
        instance.stop()


def test_malformed_record_is_never_signalled(tmp_path):
    instance = fresh_instance(tmp_path)
    bystander = subprocess.Popen(["sleep", "60"])
    try:
        record_process(instance, bystander.pid, pid=str(bystander.pid))
        instance.provision()
        assert instance.running() and instance._process is not None
        assert bystander.poll() is None
    finally:
        bystander.kill()
        bystander.wait()
        instance.stop()


def test_stop_survives_a_process_that_exits_first(tmp_path, monkeypatch):
    instance = fresh_instance(tmp_path)
    try:
        record = start_orphan(tmp_path, instance.http_port, instance.grpc_port,
                              instance.admin_port)
        instance.start()
        assert instance._adopted is not None

        def gone(pid, sig):
            raise ProcessLookupError(pid)

        monkeypatch.setattr(os, "kill", gone)
        instance.stop()
        assert not instance.pid_path.exists() and instance._log is None
    finally:
        monkeypatch.undo()
        if instance._is_alive(record):
            os.kill(record["pid"], signal.SIGKILL)


def test_a_released_instance_keeps_running_and_can_be_adopted(tmp_path):
    a = CyodaInstance(tmp_path, shutil.which("cyoda"), *free_ports(3))
    b = None
    pid = None
    try:
        a.provision()
        assert a.launched
        pid = json.loads(a.pid_path.read_text())["pid"]
        a.release()
        assert not a.running() and a._log is None and a.pid_path.exists()
        assert process_info(pid) is not None
        b = CyodaInstance(tmp_path, a.binary, *a._ports())
        b.start()
        assert not b.launched and json.loads(b.pid_path.read_text())["pid"] == pid
        b.stop()
        # The process was this test's child through `a`, which let go of it
        # without waiting: collect it, as its starter's exit would.
        try:
            os.waitpid(pid, 0)
        except ChildProcessError:
            pass
        assert process_info(pid) is None
    finally:
        for instance in (a, b):
            if instance is not None:
                instance.stop()
        if pid is not None and process_info(pid) is not None:
            os.kill(pid, signal.SIGKILL)


def test_the_process_it_launches_is_in_the_callers_process_group(tmp_path):
    instance = fresh_instance(tmp_path)
    try:
        instance.provision()
        assert instance.launched
        pid = json.loads(instance.pid_path.read_text())["pid"]
        assert os.getpgid(pid) == os.getpgrp()
    finally:
        instance.stop()


def test_a_detached_instance_is_outside_the_callers_process_group(tmp_path):
    """A SIGINT sent to the terminal's foreground group does not reach it."""
    instance = CyodaInstance(tmp_path, shutil.which("cyoda"), *free_ports(3), detached=True)
    try:
        instance.provision()
        assert instance.launched
        pid = json.loads(instance.pid_path.read_text())["pid"]
        assert os.getpgid(pid) != os.getpgrp()
    finally:
        instance.stop()


def test_a_start_that_replaces_nothing_leaves_the_recorded_process_and_launches_none(
        tmp_path, monkeypatch):
    instance = fresh_instance(tmp_path)
    other = subprocess.Popen(["sleep", "60"])
    try:
        record_process(instance, other.pid, ports=free_ports(3))
        launched = []
        monkeypatch.setattr(instance_module.subprocess, "Popen",
                            lambda *a, **k: launched.append(a))
        with pytest.raises(RuntimeError, match="left running"):
            instance.start(replace=False)
        assert launched == [] and other.poll() is None and not instance.running()
        assert json.loads(instance.pid_path.read_text())["pid"] == other.pid
    finally:
        other.kill()
        other.wait()


def test_a_start_waits_for_another_starter_of_the_same_directory(tmp_path):
    """Two starters of one data directory take turns: the second launches
    nothing while the first holds the start lock, and then finds the record
    the first wrote."""
    instance = fresh_instance(tmp_path)
    instance._prepare_dir()
    held = os.open(instance.start_lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    fcntl.flock(held, fcntl.LOCK_EX)
    starter = threading.Thread(target=instance.provision)
    try:
        starter.start()
        time.sleep(0.5)
        assert not instance.pid_path.exists() and ports_free(instance)
        os.close(held)
        held = None
        starter.join(timeout=60)
        assert instance.running()
        other = CyodaInstance(tmp_path, instance.binary, http_port=instance.http_port,
                              grpc_port=instance.grpc_port, admin_port=instance.admin_port)
        other.start()
        assert not other.launched and other.running()
        other.release()
    finally:
        if held is not None:
            os.close(held)
        starter.join(timeout=60)
        instance.stop()


def test_stop_leaves_a_record_another_starter_wrote(tmp_path, monkeypatch):
    """A stop removes the record of the process it stopped, not the record of
    a process another starter has launched and recorded meanwhile."""
    instance = fresh_instance(tmp_path)
    try:
        instance.provision()
        other = {"pid": json.loads(instance.pid_path.read_text())["pid"] + 1}
        monkeypatch.setattr(instance, "_recorded", lambda: other)
        instance.stop()
        assert instance.pid_path.exists() and ports_free(instance)
    finally:
        monkeypatch.undo()
        instance.stop()
        instance.pid_path.unlink(missing_ok=True)
