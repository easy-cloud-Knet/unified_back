"""2.8 Core hook·콜백 (I-01 ~ I-08)"""
import json

from app.db.models_web import VirtualMachine, VmJob
from app.domain.enums import JobState, VmState
from app.services.vm_commands import CreateVmCommand
from app.domain.enums import PowerAction
from tests.conftest import add_vm

HDR = {"X-Core-Token": "hook-token"}


def event(uuid="vm-1", ev="started", sub="begin", ts=1763791380):
    return {"uuid": uuid, "event": ev, "sub": sub, "ts": ts, "core_id": "core1"}


def test_hook_event_updates_and_publishes(internal_client, seed, fakes):
    """I-01"""
    add_vm(seed, "vm-1", shared_with=("u-friend",))
    seed.redis.set("vm-1", json.dumps({"uuid": "vm-1", "ip": "10.0.1.11", "status": "unknown", "time": 100}))
    r = internal_client.post("/internal/core-events", json=event(), headers=HDR)
    assert r.status_code == 200 and r.json() == {"result": "updated"}
    state = json.loads(seed.redis.get("vm-1"))
    assert state["status"] == "started begin" and state["time"] == 1763791380 and state["ip"] == "10.0.1.11"
    targets = sorted(u for u, d in fakes.publisher.of("vm.status"))
    assert targets == ["u-friend", "u-owner"]
    assert fakes.publisher.of("vm.status")[0][1] == {"vm_uuid": "vm-1", "status": "started begin",
                                                      "ts": 1763791380}


def test_older_event_ignored(internal_client, seed):
    """I-02"""
    add_vm(seed, "vm-1")
    internal_client.post("/internal/core-events", json=event(ts=200), headers=HDR)
    r = internal_client.post("/internal/core-events", json=event(ev="stopped", sub="end", ts=150), headers=HDR)
    assert r.json() == {"result": "ignored"}
    assert json.loads(seed.redis.get("vm-1"))["status"] == "started begin"


def test_event_upserts_missing_key(internal_client, seed):
    """I-03"""
    r = internal_client.post("/internal/core-events", json=event(uuid="vm-x", ev="prepare"), headers=HDR)
    assert r.status_code == 200
    assert json.loads(seed.redis.get("vm-x"))["status"] == "prepare begin"


def test_bad_token(internal_client, seed):
    """I-04"""
    r = internal_client.post("/internal/core-events", json=event(), headers={"X-Core-Token": "nope"})
    assert r.status_code == 401
    r = internal_client.post("/vm/redis", json={"UUID": "vm-1", "status": "started begin"})
    assert r.status_code == 401


def test_legacy_status_callback(internal_client, seed):
    """I-05"""
    add_vm(seed, "vm-1")
    r = internal_client.post("/vm/redis", json={"UUID": "vm-1", "status": "started begin"}, headers=HDR)
    assert r.status_code == 200 and r.json() == {"result": "status_updated"}
    assert json.loads(seed.redis.get("vm-1"))["status"] == "started begin"
    seed.clock.advance(seconds=5)
    internal_client.post("/vm/redis", json={"UUID": "vm-1", "status": "weird"}, headers=HDR)
    assert json.loads(seed.redis.get("vm-1"))["status"] == "unknown"


def test_create_failure_callback(internal_client, seed, fakes):
    """I-06"""
    t = seed.vm_commands.request_create("u-owner", CreateVmCommand(name="lab", os_id=1, type_id=1))
    seed.create_saga.handle(t.job_id)
    r = internal_client.post("/vm/redis", headers=HDR, json={
        "uuid": t.vm_id, "operation": "createVM", "code": 500,
        "errorType": "error Generating Domain", "message": "define failed"})
    assert r.status_code == 200 and r.json() == {"result": "job_failed"}
    with seed.web_db.session() as s:
        assert s.get(VmJob, t.job_id).state == JobState.FAILED.value
        vm = s.get(VirtualMachine, t.vm_id)
        assert vm.state == VmState.FAILED.value and "error Generating Domain" in vm.error
    assert fakes.dispatcher.dispatched[-1].op == "compensate_create"
    assert fakes.publisher.of("vm.job")[-1][1]["state"] == "failed"
    # 보상 작업 실행 → 정리
    seed.create_compensator.handle(fakes.dispatcher.dispatched[-1].job_id)
    assert fakes.cms.released == ["10.0.1.11"]
    assert t.vm_id not in fakes.core.domains


def test_boot_failure_callback(internal_client, seed, fakes):
    """I-07"""
    add_vm(seed, "vm-1", state=VmState.STOPPED)
    fakes.core.domains["vm-1"] = 5
    t = seed.vm_commands.request_power("u-owner", "vm-1", PowerAction.RUN)
    seed.power_handler.handle(t.job_id)
    r = internal_client.post("/vm/redis", headers=HDR, json={
        "UUID": "vm-1", "operation": "bootVM", "code": 500, "error type": "error Generating Domain"})
    assert r.json() == {"result": "job_failed"}
    with seed.web_db.session() as s:
        assert s.get(VmJob, t.job_id).state == JobState.FAILED.value
        assert s.get(VirtualMachine, "vm-1").state == VmState.STOPPED.value


def test_bad_body(internal_client, seed):
    """I-08"""
    assert internal_client.post("/vm/redis", headers=HDR, json={"foo": 1}).status_code == 400
    assert internal_client.post("/internal/core-events", headers=HDR, json={"uuid": "x"}).status_code == 400


def test_healthz_without_token(internal_client):
    """배포 healthcheck 는 Core 토큰 없이 호출한다"""
    assert internal_client.get("/healthz").status_code == 200
