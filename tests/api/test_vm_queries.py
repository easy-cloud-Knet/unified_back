"""2.4 조회 (Q-01 ~ Q-08)"""
import json

from app.db.models_core import InstInfo
from app.domain.enums import VmState
from tests.conftest import add_vm, token_for


def put_state(container, uuid, status, ts, ip="10.0.1.11"):
    container.redis.set(uuid, json.dumps({"uuid": uuid, "cpu": 2, "memory": 4, "disk": 20, "ip": ip,
                                          "status": status, "time": ts}))


def test_list_owned_and_shared(client, seed):
    """Q-01"""
    add_vm(seed, "vm-own", name="mine")
    add_vm(seed, "vm-shared", owner="u-friend", name="theirs", shared_with=("u-owner",))
    put_state(seed, "vm-own", "started begin", 1763800000)
    r = client.get("/api/vm/status", headers=token_for(seed, "u-owner"))
    assert r.status_code == 200
    rows = {v["vm_id"]: v for v in r.json()}
    assert rows["vm-own"]["is_owner"] == "admin"
    assert rows["vm-shared"]["is_owner"] == "user"
    assert rows["vm-own"]["status"] == "started begin"
    assert rows["vm-own"]["ip"] == "10.0.1.11"
    assert rows["vm-own"]["instance_type"] == "small"
    assert rows["vm-own"]["os"] == "ubuntu-24.04.qcow2"
    assert rows["vm-own"]["state"] == "running"


def test_list_without_redis_state(client, seed):
    """Q-02"""
    add_vm(seed, "vm-own")
    rows = client.get("/api/vm/status", headers=token_for(seed, "u-owner")).json()
    assert rows[0]["status"] == "unknown"


def test_list_hides_deleted(client, seed):
    add_vm(seed, "vm-del", state=VmState.DELETED)
    assert client.get("/api/vm/status", headers=token_for(seed, "u-owner")).json() == []


def test_detail_forbidden_for_stranger(client, seed):
    """Q-03"""
    add_vm(seed, "vm-own")
    assert client.get("/api/vm/vm-own/status", headers=token_for(seed, "u-stranger")).status_code == 403


def test_detail_contains_job_fields(client, seed):
    """Q-04"""
    add_vm(seed, "vm-own", shared_with=("u-friend",))
    put_state(seed, "vm-own", "started begin", 1763800000)
    r = client.get("/api/vm/vm-own/status", headers=token_for(seed, "u-friend"))
    assert r.status_code == 200
    body = r.json()
    assert body["state"] == "running" and body["current_job_id"] is None and body["error"] is None
    assert body["resources"] == {"vcpu": 2, "ram": 4, "disk": 20}
    assert body["network"] == {"ip": "10.0.1.11"}
    assert body["status"] == "started begin"


def test_options(client, seed):
    """Q-05"""
    r = client.get("/api/vm/", headers=token_for(seed, "u-owner"))
    assert r.status_code == 200
    body = r.json()
    assert {"id": 1, "typename": "small", "vcpu": 2, "ram": 4, "dsk": 20} in body["instance_types"]
    assert body["os"] == [{"id": 1, "name": "ubuntu-24.04.qcow2"}]


def test_job_lookup(client, seed):
    """Q-06"""
    add_vm(seed, "vm-own", shared_with=("u-friend",))
    job_id = client.patch("/api/vm/vm-own/state", headers=token_for(seed, "u-owner"),
                          json={"state": "stop"}).json()["job_id"]
    r = client.get(f"/api/jobs/{job_id}", headers=token_for(seed, "u-friend"))
    assert r.status_code == 200
    assert r.json()["op"] == "shutdown" and r.json()["state"] == "queued"
    assert client.get(f"/api/jobs/{job_id}", headers=token_for(seed, "u-stranger")).status_code == 403
    assert client.get("/api/jobs/nope", headers=token_for(seed, "u-owner")).status_code == 404


def test_connect_returns_guacamole_url(client, seed, fakes):
    """Q-07"""
    add_vm(seed, "vm-own")
    with seed.core_db.session() as s:
        s.add(InstInfo(uuid="vm-own", inst_ip="10.0.1.11", guac_pass="gp", inst_mem=4, inst_vcpu=2, inst_disk=20))
        s.commit()
    r = client.get("/api/vm/vm-own/connect", headers=token_for(seed, "u-owner"))
    assert r.status_code == 200
    assert r.json() == {"url": "https://doddle.kr/connect/?token=guac-token-abc"}
    assert fakes.guac_tokens.calls == [("vm-own", "gp")]


def test_connect_forbidden(client, seed):
    """Q-08"""
    add_vm(seed, "vm-own")
    assert client.get("/api/vm/vm-own/connect", headers=token_for(seed, "u-stranger")).status_code == 403


def test_connect_not_ready(client, seed):
    add_vm(seed, "vm-own", state=VmState.CREATING)
    assert client.get("/api/vm/vm-own/connect", headers=token_for(seed, "u-owner")).status_code == 409
