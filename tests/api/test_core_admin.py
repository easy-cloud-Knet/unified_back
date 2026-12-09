"""07장 관리자 API (CL-11, CL-12, CL-14 ~ CL-16)"""
from app.db.models_web import CoreHost
from app.domain.enums import CoreStatus, VmState
from tests.conftest import add_vm, token_for

ADMIN = "u-admin"


def hdr(c, user=ADMIN):
    return token_for(c, user)


def status_of(c, core_id):
    with c.web_db.session() as s:
        return s.get(CoreHost, core_id).status


def test_me_and_admin_guard(client, seed):
    """CL-14"""
    me = client.get("/api/users/me", headers=hdr(seed)).json()
    assert me == {"id": ADMIN, "username": "admin", "email": "admin@example.com", "is_admin": True}
    assert client.get("/api/users/me", headers=hdr(seed, "u-owner")).json()["is_admin"] is False
    for method, path in (("get", "/api/admin/cores"), ("get", "/api/admin/cores/join-info"),
                         ("post", "/api/admin/cores/core1/decommission"),
                         ("post", "/api/admin/cores/core1/decommission/decision"),
                         ("delete", "/api/admin/cores/core1/decommission")):
        r = getattr(client, method)(path, headers=hdr(seed, "u-owner"), **({"json": {}} if method == "post" else {}))
        assert r.status_code == 403, path
        assert r.json()["detail"] == "Admin only"


def test_list_cores(client, seed):
    """CL-16"""
    add_vm(seed, "vm-1")
    add_vm(seed, "vm-2", state=VmState.STOPPED)
    add_vm(seed, "vm-3", state=VmState.DELETED)
    rows = client.get("/api/admin/cores", headers=hdr(seed)).json()
    assert [r["core_id"] for r in rows] == ["core1", "core2"]
    c1 = rows[0]
    assert c1["status"] == "active" and c1["address"] == "10.0.0.5:8080"
    assert c1["capacity"]["total"] == {"vcpu": 16, "mem_gib": 64, "disk_gib": 500}
    assert c1["vm_counts"] == {"running": 1, "stopped": 1}
    assert c1["decommission"] is None


def test_join_info(client, seed):
    r = client.get("/api/admin/cores/join-info", headers=hdr(seed))
    assert r.json() == {"join_url": "http://10.0.0.2:8001/internal/cores/connect", "join_token": "join-secret"}


def test_decision_delete_vms(client, seed, fakes):
    """CL-11"""
    add_vm(seed, "vm-1")
    add_vm(seed, "vm-busy", state=VmState.CREATING)
    r = client.post("/api/admin/cores/core1/decommission", json={"reason": "retire"}, headers=hdr(seed))
    assert r.status_code == 202 and status_of(seed, "core1") == CoreStatus.DECOMMISSIONING.value
    r = client.post("/api/admin/cores/core1/decommission/decision", json={"action": "delete_vms"},
                    headers=hdr(seed))
    assert r.status_code == 202
    assert r.json() == {"core_id": "core1", "action": "delete_vms", "deleting": ["vm-1"], "skipped": ["vm-busy"]}
    assert [(d.op, d.core_id) for d in fakes.dispatcher.dispatched] == [("delete", "core1")]
    assert [d["state"] for _, d in fakes.publisher.of("vm.state")] == ["deleting"]


def test_decision_requires_pending_request(client, seed):
    r = client.post("/api/admin/cores/core1/decommission/decision", json={"action": "delete_vms"},
                    headers=hdr(seed))
    assert r.status_code == 409


def test_decision_migrate_not_supported(client, seed):
    """CL-12"""
    client.post("/api/admin/cores/core1/decommission", json={}, headers=hdr(seed))
    r = client.post("/api/admin/cores/core1/decommission/decision", json={"action": "migrate"}, headers=hdr(seed))
    assert r.status_code == 501 and "not supported" in r.json()["detail"]
    assert status_of(seed, "core1") == CoreStatus.DECOMMISSIONING.value
    r = client.post("/api/admin/cores/core1/decommission/decision", json={"action": "nope"}, headers=hdr(seed))
    assert r.status_code == 400


def test_decide_with_no_vms_removes_core(client, seed, fakes):
    client.post("/api/admin/cores/core2/decommission", json={}, headers=hdr(seed))
    r = client.post("/api/admin/cores/core2/decommission/decision", json={"action": "delete_vms"},
                    headers=hdr(seed))
    assert r.json()["deleting"] == []
    assert status_of(seed, "core2") == CoreStatus.REMOVED.value


def test_cancel_decommission(client, seed, fakes):
    """CL-15"""
    client.post("/api/admin/cores/core1/decommission", json={}, headers=hdr(seed))
    r = client.delete("/api/admin/cores/core1/decommission", headers=hdr(seed))
    assert r.status_code == 200 and r.json()["status"] == "active"
    client.post("/api/admin/cores/core2/decommission", json={}, headers=hdr(seed))
    from app.clients.core import CoreUnavailableError
    fakes.core_factory.for_core("core2").fail("status_host", CoreUnavailableError("down"))
    r = client.delete("/api/admin/cores/core2/decommission", headers=hdr(seed))
    assert r.json()["status"] == "disconnected"
    assert client.delete("/api/admin/cores/core1/decommission", headers=hdr(seed)).status_code == 409


def test_unknown_core_404(client, seed):
    assert client.post("/api/admin/cores/nope/decommission", json={}, headers=hdr(seed)).status_code == 404
