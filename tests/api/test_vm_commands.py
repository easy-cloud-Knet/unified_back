"""2.2 생성 접수 (C-01~C-05), 2.3 명령 접수 (P-01~P-09)"""
from app.db.models_web import CoreHost, VirtualMachine, VmJob
from app.domain.enums import JobOp, JobState, VmState
from tests.conftest import add_vm, token_for

OWNER = "u-owner"


def create(client, container, type_id=1, os_id=1, user=OWNER):
    return client.post("/api/vm/", headers=token_for(container, user),
                       json={"name": "lab", "os_id": os_id, "type_id": type_id, "ip": "", "amount": 1})


def test_create_accepted(client, seed, fakes):
    """C-01"""
    r = create(client, seed)
    assert r.status_code == 202
    body = r.json()
    assert body["state"] == "creating" and body["vm_id"] and body["job_id"]
    with seed.web_db.session() as s:
        vm = s.get(VirtualMachine, body["vm_id"])
        assert vm.state == VmState.CREATING.value and vm.core_id == "core1"
        assert vm.owner_id == OWNER and vm.current_job_id == body["job_id"]
        job = s.get(VmJob, body["job_id"])
        assert job.op == JobOp.CREATE.value and job.state == JobState.QUEUED.value
        core = s.get(CoreHost, "core1")
        assert (core.reserved_vcpu, core.reserved_mem_gib, core.reserved_disk_gib) == (2, 4, 20)
    assert [(d.job_id, d.op, d.core_id) for d in fakes.dispatcher.dispatched] == [(body["job_id"], "create", "core1")]


def test_create_invalid_type_or_os(client, seed):
    """C-02"""
    assert create(client, seed, type_id=99).status_code == 400
    assert create(client, seed, os_id=99).status_code == 400
    with seed.web_db.session() as s:
        assert s.query(VirtualMachine).count() == 0
        assert s.query(VmJob).count() == 0


def test_create_no_capacity(client, seed, fakes):
    """C-03"""
    r = create(client, seed, type_id=2)
    assert r.status_code == 409
    assert r.json()["detail"] == "no capacity"
    with seed.web_db.session() as s:
        assert s.get(CoreHost, "core1").reserved_vcpu == 0
        assert s.query(VirtualMachine).count() == 0
    assert fakes.dispatcher.dispatched == []


def test_create_skips_dead_core_and_picks_other(client, seed, fakes):
    """C-04"""
    with seed.web_db.session() as s:
        s.get(CoreHost, "core1").is_alive = False
        s.commit()
    r = create(client, seed)
    assert r.status_code == 202
    assert fakes.dispatcher.dispatched[-1].core_id == "core2"


def test_create_broker_down_keeps_job_queued(client, seed, fakes):
    """C-05"""
    fakes.dispatcher.fail_next = True
    r = create(client, seed)
    assert r.status_code == 202
    with seed.web_db.session() as s:
        assert s.get(VmJob, r.json()["job_id"]).state == JobState.QUEUED.value


def change_state(client, container, vm_id, state, user=OWNER):
    return client.patch(f"/api/vm/{vm_id}/state", headers=token_for(container, user), json={"state": state})


def test_owner_run(client, seed, fakes):
    """P-01"""
    add_vm(seed, "vm-1", state=VmState.STOPPED, core_id="core2")
    r = change_state(client, seed, "vm-1", "run")
    assert r.status_code == 202
    job_id = r.json()["job_id"]
    with seed.web_db.session() as s:
        assert s.get(VmJob, job_id).op == JobOp.START.value
    assert fakes.dispatcher.dispatched[-1].core_id == "core2"
    assert fakes.dispatcher.dispatched[-1].op == "start"


def test_shared_member_stop(client, seed, fakes):
    """P-02"""
    add_vm(seed, "vm-1", shared_with=("u-friend",))
    r = change_state(client, seed, "vm-1", "stop", user="u-friend")
    assert r.status_code == 202
    assert fakes.dispatcher.dispatched[-1].op == "shutdown"


def test_stranger_forbidden(client, seed):
    """P-03"""
    add_vm(seed, "vm-1")
    assert change_state(client, seed, "vm-1", "run", user="u-stranger").status_code == 403


def test_job_in_progress_conflict(client, seed):
    """P-04"""
    add_vm(seed, "vm-1")
    assert change_state(client, seed, "vm-1", "stop").status_code == 202
    r = change_state(client, seed, "vm-1", "run")
    assert r.status_code == 409
    assert r.json()["detail"] == "job in progress"


def test_invalid_state_value(client, seed):
    """P-05"""
    add_vm(seed, "vm-1")
    assert change_state(client, seed, "vm-1", "explode").status_code == 400


def test_member_cannot_terminate_or_delete(client, seed):
    """P-06"""
    add_vm(seed, "vm-1", shared_with=("u-friend",))
    assert change_state(client, seed, "vm-1", "terminate", user="u-friend").status_code == 403
    r = client.delete("/api/vm/vm-1", headers=token_for(seed, "u-friend"))
    assert r.status_code == 403


def test_owner_delete(client, seed, fakes):
    """P-07"""
    add_vm(seed, "vm-1")
    r = client.delete("/api/vm/vm-1", headers=token_for(seed, OWNER))
    assert r.status_code == 202
    assert r.json()["state"] == "deleting"
    with seed.web_db.session() as s:
        assert s.get(VirtualMachine, "vm-1").state == VmState.DELETING.value
    assert fakes.dispatcher.dispatched[-1].op == "delete"


def test_terminate_is_delete(client, seed, fakes):
    add_vm(seed, "vm-1")
    assert change_state(client, seed, "vm-1", "terminate").status_code == 202
    assert fakes.dispatcher.dispatched[-1].op == "delete"


def test_delete_creating_vm_conflict(client, seed):
    """P-08"""
    add_vm(seed, "vm-1", state=VmState.CREATING)
    assert client.delete("/api/vm/vm-1", headers=token_for(seed, OWNER)).status_code == 409


def test_unknown_vm(client, seed):
    """P-09"""
    assert change_state(client, seed, "nope", "run").status_code == 404
    assert client.delete("/api/vm/nope", headers=token_for(seed, OWNER)).status_code == 404


def test_deleted_vm_is_not_found(client, seed):
    add_vm(seed, "vm-1", state=VmState.DELETED)
    assert change_state(client, seed, "vm-1", "run").status_code == 404


def test_rename(client, seed):
    add_vm(seed, "vm-1")
    r = client.patch("/api/vm/vm-1/name", headers=token_for(seed, OWNER), json={"new_name": "renamed"})
    assert r.status_code == 200 and r.json()["new_name"] == "renamed"
    r = client.patch("/api/vm/vm-1/name", headers=token_for(seed, "u-stranger"), json={"new_name": "x"})
    assert r.status_code == 403
