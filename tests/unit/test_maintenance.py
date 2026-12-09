"""2.10 유지보수 (M-01 ~ M-05)"""
import json

from app.clients.core import CoreUnavailableError
from app.db.models_web import CoreHost, VirtualMachine, VmJob
from app.domain.enums import JobState, VmState
from app.services.vm_commands import CreateVmCommand
from tests.conftest import add_vm


def host(c, core_id="core1"):
    with c.web_db.session() as s:
        h = s.get(CoreHost, core_id)
        s.expunge(h)
        return h


def test_sync_core_updates_totals(seed, fakes):
    """M-01"""
    with seed.web_db.session() as s:
        h = s.get(CoreHost, "core1")
        h.is_alive, h.fail_count, h.total_vcpu = False, 2, None
        s.commit()
    seed.core_sync.sync_core("core1")
    h = host(seed)
    assert (h.total_vcpu, h.total_mem_gib, h.total_disk_gib) == (16, 64, 500)
    assert h.is_alive and h.fail_count == 0 and h.last_seen_at is not None


def test_sync_core_marks_dead_after_three_failures(seed, fakes):
    """M-02"""
    for _ in range(3):
        fakes.core.fail("status_host", CoreUnavailableError("down"))
        seed.core_sync.sync_core("core1")
    h = host(seed)
    assert not h.is_alive and h.fail_count == 3


def test_sync_vm_states_corrects_redis(seed, fakes):
    """M-03"""
    add_vm(seed, "vm-1")
    add_vm(seed, "vm-2")
    seed.redis.set("vm-1", json.dumps({"uuid": "vm-1", "status": "started begin", "time": 1}))
    seed.redis.set("vm-2", json.dumps({"uuid": "vm-2", "status": "started begin", "time": 1}))
    fakes.core.domains.update({"vm-1": 5, "vm-2": 1})
    report = seed.core_sync.sync_vm_states("core1")
    assert json.loads(seed.redis.get("vm-1"))["status"] == "stopped end"
    assert json.loads(seed.redis.get("vm-2"))["status"] == "started begin"
    assert report.corrected == ["vm-1"]


def test_sync_vm_states_reports_orphans(seed, fakes):
    add_vm(seed, "vm-db-only")
    fakes.core.domains["vm-core-only"] = 1
    report = seed.core_sync.sync_vm_states("core1")
    assert report.missing_on_core == ["vm-db-only"]
    assert report.unknown_on_core == ["vm-core-only"]


def test_reaper_requeues_once_then_fails(seed, fakes):
    """M-04, M-05"""
    fakes.dispatcher.fail_next = True
    t = seed.vm_commands.request_create("u-owner", CreateVmCommand(name="lab", os_id=1, type_id=1))
    assert fakes.dispatcher.dispatched == []
    fakes.clock.advance(minutes=2)
    seed.reaper.reap()
    assert [d.job_id for d in fakes.dispatcher.dispatched] == [t.job_id]
    fakes.clock.advance(minutes=2)
    seed.reaper.reap()
    with seed.web_db.session() as s:
        assert s.get(VmJob, t.job_id).state == JobState.FAILED.value
        assert s.get(VirtualMachine, t.vm_id).state == VmState.FAILED.value
        assert s.get(CoreHost, "core1").reserved_vcpu == 0
    assert fakes.publisher.of("vm.job")[-1][1]["error"] == "enqueue timeout"


def test_reaper_ignores_fresh_jobs(seed, fakes):
    seed.vm_commands.request_create("u-owner", CreateVmCommand(name="lab", os_id=1, type_id=1))
    seed.reaper.reap()
    assert len(fakes.dispatcher.dispatched) == 1


def test_register_cores_is_idempotent(container):
    container.register_cores()
    container.register_cores()
    with container.web_db.session() as s:
        hosts = s.query(CoreHost).order_by(CoreHost.idx).all()
        assert [(h.id, h.idx, h.address) for h in hosts] == [("core1", 0, "10.0.0.5:8080"),
                                                            ("core2", 1, "10.0.0.6:8080")]
