"""2.7 시작·정지·삭제 (W-P1~W-P5, W-D1~W-D4)"""
import json

import pytest

from app.clients.core import CoreOperationError, CoreUnavailableError
from app.db.models_core import InstInfo, InstLoc
from app.db.models_web import CoreHost, VirtualMachine, VmJob
from app.domain.enums import JobState, PowerAction, VmState
from app.services.vm_commands import CreateVmCommand
from app.workers.handlers.base import RetryableJobError
from tests.conftest import add_vm


def job_state(c, job_id):
    with c.web_db.session() as s:
        return s.get(VmJob, job_id).state


def vm_state(c, vm_id):
    with c.web_db.session() as s:
        return s.get(VirtualMachine, vm_id).state


@pytest.fixture
def stopped_vm(seed, fakes):
    add_vm(seed, "vm-1", state=VmState.STOPPED)
    fakes.core.domains["vm-1"] = 5
    return "vm-1"


@pytest.fixture
def running_vm(seed, fakes):
    add_vm(seed, "vm-1", state=VmState.RUNNING)
    fakes.core.domains["vm-1"] = 1
    return "vm-1"


def test_boot_ok(seed, fakes, stopped_vm):
    """W-P1"""
    t = seed.vm_commands.request_power("u-owner", stopped_vm, PowerAction.RUN)
    seed.power_handler.handle(t.job_id)
    assert job_state(seed, t.job_id) == JobState.SUCCEEDED.value
    assert vm_state(seed, stopped_vm) == VmState.RUNNING.value
    assert fakes.core.calls[0] == ("boot_vm", "vm-1")


def test_boot_500_but_already_running(seed, fakes, running_vm):
    """W-P2"""
    t = seed.vm_commands.request_power("u-owner", running_vm, PowerAction.RUN)
    seed.power_handler.handle(t.job_id)
    assert job_state(seed, t.job_id) == JobState.SUCCEEDED.value


def test_boot_500_and_still_off(seed, fakes, stopped_vm):
    """W-P3"""
    fakes.core.fail("boot_vm", CoreOperationError(500, "error Generating Domain", "x"),
                    CoreOperationError(500, "error Generating Domain", "x"))
    t = seed.vm_commands.request_power("u-owner", stopped_vm, PowerAction.RUN)
    with pytest.raises(RetryableJobError):
        seed.power_handler.handle(t.job_id, final_attempt=False)
    seed.power_handler.handle(t.job_id, final_attempt=True)
    assert job_state(seed, t.job_id) == JobState.FAILED.value
    assert vm_state(seed, stopped_vm) == VmState.STOPPED.value


def test_shutdown_already_off_is_success(seed, fakes, stopped_vm):
    """W-P4"""
    t = seed.vm_commands.request_power("u-owner", stopped_vm, PowerAction.STOP)
    seed.power_handler.handle(t.job_id)
    assert job_state(seed, t.job_id) == JobState.SUCCEEDED.value
    assert vm_state(seed, stopped_vm) == VmState.STOPPED.value


def test_shutdown_ok_updates_redis(seed, fakes, running_vm):
    seed.redis.set("vm-1", json.dumps({"uuid": "vm-1", "status": "started begin", "time": 1}))
    t = seed.vm_commands.request_power("u-owner", running_vm, PowerAction.STOP)
    seed.power_handler.handle(t.job_id)
    assert vm_state(seed, running_vm) == VmState.STOPPED.value
    assert json.loads(seed.redis.get("vm-1"))["status"] == "stopped end"


def test_core_unavailable_retries(seed, fakes, stopped_vm):
    """W-P5"""
    fakes.core.fail("boot_vm", CoreUnavailableError("conn refused"))
    t = seed.vm_commands.request_power("u-owner", stopped_vm, PowerAction.RUN)
    with pytest.raises(RetryableJobError):
        seed.power_handler.handle(t.job_id, final_attempt=False)


def created_vm(seed):
    t = seed.vm_commands.request_create("u-owner", CreateVmCommand(name="lab", os_id=1, type_id=1))
    seed.create_saga.handle(t.job_id)
    return t.vm_id


def test_delete_ok(seed, fakes):
    """W-D1, W-D4"""
    vm_id = created_vm(seed)
    t = seed.vm_commands.request_delete("u-owner", vm_id)
    seed.delete_handler.handle(t.job_id)
    assert job_state(seed, t.job_id) == JobState.SUCCEEDED.value
    assert vm_state(seed, vm_id) == VmState.DELETED.value
    assert fakes.cms.released == ["10.0.1.11"]
    assert vm_id in fakes.guac.cleaned
    assert seed.redis.get(vm_id) is None
    with seed.core_db.session() as s:
        assert s.get(InstInfo, vm_id) is None and s.get(InstLoc, vm_id) is None
    with seed.web_db.session() as s:
        h = s.get(CoreHost, "core1")
        assert (h.reserved_vcpu, h.reserved_mem_gib, h.reserved_disk_gib) == (0, 0, 0)


def test_delete_domain_not_found_is_success(seed, fakes):
    """W-D2"""
    vm_id = created_vm(seed)
    fakes.core.domains.clear()
    t = seed.vm_commands.request_delete("u-owner", vm_id)
    seed.delete_handler.handle(t.job_id)
    assert vm_state(seed, vm_id) == VmState.DELETED.value


def test_delete_failure_keeps_resources(seed, fakes):
    """W-D3"""
    vm_id = created_vm(seed)
    fakes.core.fail("delete_vm", CoreOperationError(500, "Error Deleting Domain", "x"))
    t = seed.vm_commands.request_delete("u-owner", vm_id)
    seed.delete_handler.handle(t.job_id, final_attempt=True)
    assert job_state(seed, t.job_id) == JobState.FAILED.value
    assert vm_state(seed, vm_id) == VmState.FAILED.value
    assert fakes.cms.released == []
    # 다시 삭제하면 성공
    t2 = seed.vm_commands.request_delete("u-owner", vm_id)
    seed.delete_handler.handle(t2.job_id)
    assert vm_state(seed, vm_id) == VmState.DELETED.value
