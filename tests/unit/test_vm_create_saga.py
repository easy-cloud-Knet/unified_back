"""2.6 생성 사가 (W-C1 ~ W-C9)"""
import json

import pytest

from app.clients.core import (
    CoreBadRequestError,
    CoreConflictError,
    CoreOperationError,
    CoreUnavailableError,
)
from app.db.models_core import InstInfo, InstLoc, SubnetRow
from app.db.models_web import CoreHost, VirtualMachine, VmJob
from app.domain.enums import JobState, VmState
from app.services.vm_commands import CreateVmCommand
from app.workers.handlers.base import RetryableJobError


@pytest.fixture
def ticket(seed):
    return seed.vm_commands.request_create("u-owner", CreateVmCommand(name="lab", os_id=1, type_id=1))


def job_and_vm(c, ticket):
    with c.web_db.session() as s:
        job = s.get(VmJob, ticket.job_id)
        vm = s.get(VirtualMachine, ticket.vm_id)
        s.expunge_all()
        return job, vm


def reserved(c, core_id="core1"):
    with c.web_db.session() as s:
        h = s.get(CoreHost, core_id)
        return h.reserved_vcpu, h.reserved_mem_gib, h.reserved_disk_gib


def test_happy_path(seed, fakes, ticket):
    """W-C1"""
    seed.create_saga.handle(ticket.job_id)
    job, vm = job_and_vm(seed, ticket)
    assert job.state == JobState.SUCCEEDED.value and job.step == "persisted"
    assert vm.state == VmState.RUNNING.value and vm.error is None
    with seed.core_db.session() as s:
        info = s.get(InstInfo, ticket.vm_id)
        assert info.inst_ip == "10.0.1.11" and info.guac_pass == "guacpass1234"
        assert s.get(InstLoc, ticket.vm_id).core == 0
        assert s.get(SubnetRow, 1).last_subnet == "10.0.1.11"
    state = json.loads(seed.redis.get(ticket.vm_id))
    assert state["ip"] == "10.0.1.11" and state["status"] == "unknown"
    states = [d["state"] for u, d in fakes.publisher.of("vm.job")]
    assert states == ["running", "succeeded"]
    assert seed.redis.get(f"lock:vm:{ticket.vm_id}") is None
    assert fakes.guac.configured[ticket.vm_id]["username"] == "doddle"


def test_core_payload_uses_new_spec(seed, fakes, ticket):
    """W-C2"""
    seed.create_saga.handle(ticket.job_id)
    name, payload = fakes.core.calls[-1]
    assert name == "create_vm"
    assert payload == {
        "domName": ticket.vm_id,
        "uuid": ticket.vm_id,
        "os": "ubuntu-24.04.qcow2",
        "hwInfo": {"cpu": 2, "memory": 4, "disk": 20},
        "network": {"ips": ["10.0.1.11"], "NetType": 0},
        "users": [{"name": "doddle", "groups": "wheel", "passWord": "Doddle1234", "ssh": ["ssh-rsa AAAAFAKE"]}],
        "sdnUUID": "sdn-11",
        "macAddr": "52:54:00:00:00:0b",
    }


def assert_compensated(c, fakes, ticket):
    job, vm = job_and_vm(c, ticket)
    assert job.state == JobState.FAILED.value and job.error
    assert vm.state == VmState.FAILED.value and vm.error
    assert fakes.cms.released == ["10.0.1.11"]
    assert ticket.vm_id in fakes.guac.cleaned
    assert c.redis.get(ticket.vm_id) is None
    assert reserved(c) == (0, 0, 0)
    assert [d["state"] for u, d in fakes.publisher.of("vm.job")][-1] == "failed"


def test_core_bad_request_compensates_without_retry(seed, fakes, ticket):
    """W-C3"""
    fakes.core.fail("create_vm", CoreBadRequestError(400, "Error Not Found", "decode"))
    seed.create_saga.handle(ticket.job_id, final_attempt=False)
    assert_compensated(seed, fakes, ticket)


def test_core_500_final_attempt_compensates(seed, fakes, ticket):
    """W-C4"""
    fakes.core.fail("create_vm", CoreOperationError(500, "error Generating Domain", "boom"))
    seed.create_saga.handle(ticket.job_id, final_attempt=True)
    assert_compensated(seed, fakes, ticket)


def test_core_500_with_retries_left(seed, fakes, ticket):
    """W-C5, W-C6"""
    fakes.core.fail("create_vm", CoreOperationError(500, "error Generating Domain", "boom"))
    with pytest.raises(RetryableJobError):
        seed.create_saga.handle(ticket.job_id, final_attempt=False)
    job, _ = job_and_vm(seed, ticket)
    assert job.state == JobState.RUNNING.value and job.checkpoint["ip"] == "10.0.1.11"
    assert seed.redis.get(f"lock:vm:{ticket.vm_id}") is None
    seed.create_saga.handle(ticket.job_id, final_attempt=False)
    job, vm = job_and_vm(seed, ticket)
    assert job.state == JobState.SUCCEEDED.value and job.attempts == 2
    assert len(fakes.cms.requests) == 1


def test_timeout_but_domain_exists(seed, fakes, ticket):
    """W-C7"""
    original = fakes.core.create_vm

    def create_then_timeout(payload):
        original(payload)
        raise CoreUnavailableError("read timeout")

    fakes.core.create_vm = create_then_timeout
    seed.create_saga.handle(ticket.job_id, final_attempt=False)
    job, vm = job_and_vm(seed, ticket)
    assert job.state == JobState.SUCCEEDED.value and vm.state == VmState.RUNNING.value


def test_timeout_and_missing_retries(seed, fakes, ticket):
    fakes.core.fail("create_vm", CoreUnavailableError("timeout"))
    with pytest.raises(RetryableJobError):
        seed.create_saga.handle(ticket.job_id, final_attempt=False)


def test_conflict_means_already_created(seed, fakes, ticket):
    """W-C8"""
    fakes.core.domains[ticket.vm_id] = 1
    fakes.core.fail("create_vm", CoreConflictError(409, "Invalid parameter entered", "exists"))
    seed.create_saga.handle(ticket.job_id)
    job, _ = job_and_vm(seed, ticket)
    assert job.state == JobState.SUCCEEDED.value


def test_redelivered_finished_job_is_noop(seed, fakes, ticket):
    """W-C9"""
    seed.create_saga.handle(ticket.job_id)
    calls = len(fakes.core.calls)
    seed.create_saga.handle(ticket.job_id)
    assert len(fakes.core.calls) == calls


def test_cms_failure_reverts_last_subnet(seed, fakes, ticket):
    """W-C10"""
    fakes.cms.failures.append(ConnectionError("cms down"))
    seed.create_saga.handle(ticket.job_id, final_attempt=True)
    with seed.core_db.session() as s:
        assert s.get(SubnetRow, 1).last_subnet == "10.0.0.1"
    job, vm = job_and_vm(seed, ticket)
    assert job.state == JobState.FAILED.value and vm.state == VmState.FAILED.value
    assert fakes.core.calls == []
    assert reserved(seed) == (0, 0, 0)


def test_lock_held_by_other_worker_retries(seed, ticket):
    seed.redis.set(f"lock:vm:{ticket.vm_id}", "other")
    with pytest.raises(RetryableJobError):
        seed.create_saga.handle(ticket.job_id)
