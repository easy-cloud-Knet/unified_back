"""07장 Core 수명주기: 연결·끊김·재연결 (CL-01 ~ CL-10, CL-13)"""
import hashlib
import json

from app.clients.core import CoreUnavailableError
from app.db.models_web import CoreHost, VirtualMachine, VmJob
from app.domain.enums import CoreStatus, JobState, PowerAction, VmState
from app.services.vm_commands import CreateVmCommand
from tests.conftest import add_vm, token_for

JOIN = {"X-Join-Token": "join-secret"}


def connect(internal_client, machine_id="m-new", address="10.0.0.9:8080", vms=None, headers=JOIN):
    body = {"machine_id": machine_id, "address": address, "hostname": "core-x"}
    if vms is not None:
        body["vms"] = vms
    return internal_client.post("/internal/cores/connect", json=body, headers=headers)


def core(c, core_id) -> CoreHost:
    with c.web_db.session() as s:
        h = s.get(CoreHost, core_id)
        s.expunge(h)
        return h


def vm(c, vm_id) -> VirtualMachine:
    with c.web_db.session() as s:
        v = s.get(VirtualMachine, vm_id)
        s.expunge(v)
        return v


def alerts(fakes, kind=None):
    return [(u, d) for u, d in fakes.publisher.of("core.alert") if kind is None or d["kind"] == kind]


def kill_core(c, fakes, core_id="core1"):
    for _ in range(3):
        fakes.core_factory.for_core(core_id).fail("status_host", CoreUnavailableError("down"))
        c.core_sync.sync_core(core_id)


# ---------------------------------------------------------------- 초기 연결
def test_join_token_required(internal_client, seed, container):
    """CL-01"""
    assert connect(internal_client, headers={}).status_code == 401
    assert connect(internal_client, headers={"X-Join-Token": "wrong"}).status_code == 401
    container.settings.core_join_token = ""
    assert connect(internal_client).status_code == 503


def test_connect_new_core(internal_client, seed, fakes):
    """CL-02"""
    r = connect(internal_client, vms=[])
    assert r.status_code == 200
    body = r.json()
    assert body["result"] == "new" and body["core_id"] == "core3"
    assert body["events_url"] == "http://10.0.0.2:8001/internal/core-events"
    assert body["callback_url"] == "http://10.0.0.2:8001/vm/redis"
    h = core(seed, "core3")
    assert h.idx == 2 and h.machine_id == "m-new" and h.address == "10.0.0.9:8080"
    assert h.status == CoreStatus.ACTIVE.value and h.is_alive
    assert h.token_hash == hashlib.sha256(body["core_token"].encode()).hexdigest()
    assert (h.total_vcpu, h.total_mem_gib, h.total_disk_gib) == (16, 64, 500)   # 연결 직후 용량 조회
    assert "core3" in fakes.queues.ensured
    assert [u for u, _ in alerts(fakes, "connected")] == ["u-admin"]


def test_connect_adopts_preconfigured_core_by_address(internal_client, seed, fakes):
    """CL-03"""
    r = connect(internal_client, machine_id="m-1", address="10.0.0.5:8080", vms=[])
    assert r.json()["result"] == "adopted" and r.json()["core_id"] == "core1"
    assert core(seed, "core1").machine_id == "m-1"
    again = connect(internal_client, machine_id="m-1", address="10.0.0.5:8080", vms=[])
    assert again.json()["result"] == "reconnected" and again.json()["core_id"] == "core1"
    assert again.json()["core_token"] != r.json()["core_token"]      # 연결마다 새 토큰


def test_core_token_authenticates_hook(internal_client, seed):
    """CL-04"""
    token = connect(internal_client, vms=[]).json()["core_token"]
    ev = {"uuid": "vm-x", "event": "started", "sub": "begin", "ts": 10}
    assert internal_client.post("/internal/core-events", json=ev, headers={"X-Core-Token": token}).status_code == 200
    assert internal_client.post("/internal/core-events", json=ev, headers={"X-Core-Token": "zzz"}).status_code == 401
    assert internal_client.post("/internal/core-events", json=ev,
                                headers={"X-Core-Token": "hook-token"}).status_code == 200


# ---------------------------------------------------------------- 끊김
def test_disconnect_marks_vms_and_alerts(seed, fakes):
    """CL-05"""
    add_vm(seed, "vm-run", state=VmState.RUNNING, shared_with=("u-friend",))
    add_vm(seed, "vm-stop", state=VmState.STOPPED)
    add_vm(seed, "vm-new", state=VmState.CREATING)
    add_vm(seed, "vm-other", core_id="core2")
    kill_core(seed, fakes)
    h = core(seed, "core1")
    assert h.status == CoreStatus.DISCONNECTED.value and not h.is_alive and h.disconnected_at is not None
    assert vm(seed, "vm-run").state == VmState.DISCONNECTED.value
    assert vm(seed, "vm-stop").state == VmState.DISCONNECTED.value
    assert vm(seed, "vm-new").state == VmState.CREATING.value
    assert vm(seed, "vm-other").state == VmState.RUNNING.value
    states = sorted((u, d["vm_uuid"], d["state"]) for u, d in fakes.publisher.of("vm.state"))
    assert states == [("u-friend", "vm-run", "disconnected"), ("u-owner", "vm-run", "disconnected"),
                      ("u-owner", "vm-stop", "disconnected")]
    assert [d["vm_count"] for _, d in alerts(fakes, "disconnected")] == [2]
    assert [e for e, _, _ in fakes.email.notices] == ["admin@example.com"]
    kill_core(seed, fakes)          # 이미 끊긴 Core는 다시 알리지 않는다
    assert len(alerts(fakes, "disconnected")) == 1


def test_disconnected_vm_rejects_commands(client, seed, fakes):
    """CL-06"""
    add_vm(seed, "vm-1", state=VmState.RUNNING)
    kill_core(seed, fakes)
    hdr = token_for(seed, "u-owner")
    r = client.patch("/api/vm/vm-1/state", json={"state": "run"}, headers=hdr)
    assert r.status_code == 409 and r.json()["detail"] == "core disconnected"
    assert client.delete("/api/vm/vm-1", headers=hdr).status_code == 409
    assert client.get("/api/vm/vm-1/connect", headers=hdr).status_code == 409
    ticket = seed.vm_commands.request_create("u-owner", CreateVmCommand("x", 1, 1))
    assert vm(seed, ticket.vm_id).core_id == "core2"          # 끊긴 Core에는 배치하지 않는다


# ---------------------------------------------------------------- 재연결
def test_reconnect_restores_lost_vms(internal_client, seed, fakes):
    """CL-07"""
    connect(internal_client, machine_id="m-1", address="10.0.0.5:8080", vms=[])
    for vid in ("vm-a", "vm-b", "vm-gone"):
        add_vm(seed, vid, state=VmState.RUNNING)
    kill_core(seed, fakes)
    fakes.core_factory.by_address["10.0.0.5:8080"] = fakes.core
    fakes.core.domains.update({"vm-a": 1, "vm-b": 5, "vm-stray": 1})
    r = connect(internal_client, machine_id="m-1", address="10.0.0.5:8080")      # vms 생략 → Core에 물어봄
    body = r.json()
    assert body["result"] == "reconnected" and body["core_id"] == "core1"
    assert sorted(body["restored"]) == ["vm-a", "vm-b"]
    assert body["missing"] == ["vm-gone"] and body["unknown"] == ["vm-stray"]
    assert vm(seed, "vm-a").state == VmState.RUNNING.value
    assert vm(seed, "vm-b").state == VmState.STOPPED.value
    gone = vm(seed, "vm-gone")
    assert gone.state == VmState.FAILED.value and "not found on core" in gone.error
    assert json.loads(seed.redis.get("vm-b"))["status"] == "stopped end"
    h = core(seed, "core1")
    assert h.status == CoreStatus.ACTIVE.value and h.is_alive and h.fail_count == 0
    assert alerts(fakes, "reconnected")


def test_reconnect_mismatch_registers_new_core(internal_client, seed, fakes):
    """CL-08"""
    connect(internal_client, machine_id="m-1", address="10.0.0.5:8080", vms=[])
    add_vm(seed, "vm-a", state=VmState.RUNNING)
    kill_core(seed, fakes)
    r = connect(internal_client, machine_id="m-1", address="10.0.0.5:8080", vms=["vm-zzz"])
    body = r.json()
    assert body["result"] == "new" and body["core_id"] == "core3"
    old = core(seed, "core1")
    assert old.status == CoreStatus.DISCONNECTED.value and old.machine_id is None
    assert vm(seed, "vm-a").state == VmState.DISCONNECTED.value
    assert core(seed, "core3").machine_id == "m-1"
    assert alerts(fakes, "replaced")


def test_heartbeat_recovery(seed, fakes):
    """CL-09"""
    add_vm(seed, "vm-a", state=VmState.RUNNING)
    kill_core(seed, fakes)
    fakes.core.domains["vm-a"] = 1
    seed.core_sync.sync_core("core1")
    assert core(seed, "core1").status == CoreStatus.ACTIVE.value
    assert vm(seed, "vm-a").state == VmState.RUNNING.value

    add_vm(seed, "vm-b", core_id="core2")
    kill_core(seed, fakes, "core2")
    fakes.core_factory.for_core("core2").domains["vm-other"] = 1
    seed.core_sync.sync_core("core2")
    assert core(seed, "core2").status == CoreStatus.DISCONNECTED.value
    assert alerts(fakes, "mismatch")


# ---------------------------------------------------------------- 삭제 요청 (Core 측)
def test_core_requests_decommission(internal_client, seed, fakes):
    """CL-10"""
    token = connect(internal_client, machine_id="m-1", address="10.0.0.5:8080", vms=[]).json()["core_token"]
    add_vm(seed, "vm-a")
    assert internal_client.post("/internal/cores/decommission", json={},
                                headers={"X-Core-Token": "hook-token"}).status_code == 401
    r = internal_client.post("/internal/cores/decommission", json={"reason": "uninstall"},
                             headers={"X-Core-Token": token})
    assert r.status_code == 202 and r.json()["core_id"] == "core1"
    h = core(seed, "core1")
    assert h.status == CoreStatus.DECOMMISSIONING.value and not h.is_alive
    assert h.decommission_requested_by == "core" and h.decommission_reason == "uninstall"
    assert [d["vm_count"] for _, d in alerts(fakes, "decommission_requested")] == [1]
    assert any("delete" in body.lower() and "migrat" in body.lower() for _, _, body in fakes.email.notices)


def test_decommission_purges_when_core_unreachable(seed, fakes):
    """CL-13"""
    add_vm(seed, "vm-a")
    add_vm(seed, "vm-b", state=VmState.STOPPED)
    seed.core_lifecycle.request_decommission("core1", "u-admin", "hw failure")
    result = seed.core_lifecycle.decide("core1", "u-admin", "delete_vms")
    assert sorted(result.deleting) == ["vm-a", "vm-b"] and result.skipped == []
    jobs = [d for d in fakes.dispatcher.dispatched if d.op == "delete"]
    assert len(jobs) == 2
    fakes.core.fail("delete_vm", CoreUnavailableError("gone"), CoreUnavailableError("gone"))
    for j in jobs:
        seed.delete_handler.handle(j.job_id, final_attempt=False)
        with seed.web_db.session() as s:
            assert s.get(VmJob, j.job_id).state == JobState.SUCCEEDED.value
    assert vm(seed, "vm-a").state == VmState.DELETED.value
    h = core(seed, "core1")
    assert h.status == CoreStatus.REMOVED.value and h.token_hash is None
    assert fakes.queues.dropped == ["core1"]
    assert alerts(fakes, "removed")


def test_unknown_power_action_after_decommission_request(client, seed):
    add_vm(seed, "vm-a")
    seed.core_lifecycle.request_decommission("core1", "u-admin", None)
    r = client.patch("/api/vm/vm-a/state", json={"state": PowerAction.STOP.value},
                     headers=token_for(seed, "u-owner"))
    assert r.status_code == 409 and r.json()["detail"] == "core is being removed"
