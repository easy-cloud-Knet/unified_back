"""2.5 공유·관리자 이전 (S-01 ~ S-11)"""
from app.db.models_web import VirtualMachine, VmSharedUser
from tests.conftest import add_vm, token_for

OWNER, FRIEND, STRANGER = "u-owner", "u-friend", "u-stranger"


def invite(client, c, email="friend@example.com", user=OWNER, vm="vm-1"):
    return client.post(f"/api/vm/{vm}/shared-users", params={"email": email}, headers=token_for(c, user))


def test_invite_publishes_event(client, seed, fakes):
    """S-01"""
    add_vm(seed, "vm-1")
    r = invite(client, seed)
    assert r.status_code == 200 and r.json()["msg"] == "Invitation sent (pending)"
    events = fakes.publisher.of("invitation")
    assert events[0][0] == FRIEND
    assert events[0][1]["vm_id"] == "vm-1" and events[0][1]["owner_email"] == "owner@example.com"


def test_invite_self_or_duplicate(client, seed):
    """S-02"""
    add_vm(seed, "vm-1")
    assert invite(client, seed, email="owner@example.com").status_code == 400
    invite(client, seed)
    assert invite(client, seed).status_code == 400
    assert invite(client, seed, user=STRANGER).status_code == 403


def test_reinvite_after_reject(client, seed):
    """S-03"""
    add_vm(seed, "vm-1")
    invite(client, seed)
    client.patch("/api/vm/vm-1/shared-users/reject", headers=token_for(seed, FRIEND))
    r = invite(client, seed)
    assert r.json()["msg"] == "Re-invitation sent (pending)"


def test_accept_then_list_contains_vm(client, seed):
    """S-04"""
    add_vm(seed, "vm-1")
    invite(client, seed)
    r = client.patch("/api/vm/vm-1/shared-users/accept", headers=token_for(seed, FRIEND))
    assert r.status_code == 200
    rows = client.get("/api/vm/status", headers=token_for(seed, FRIEND)).json()
    assert [v["vm_id"] for v in rows] == ["vm-1"]


def test_accept_expired(client, seed, fakes):
    """S-05"""
    add_vm(seed, "vm-1")
    invite(client, seed)
    fakes.clock.advance(days=8)
    r = client.patch("/api/vm/vm-1/shared-users/accept", headers=token_for(seed, FRIEND))
    assert r.status_code == 400
    with seed.web_db.session() as s:
        assert s.query(VmSharedUser).one().status == "rejected"


def test_leave(client, seed):
    """S-06"""
    add_vm(seed, "vm-1", shared_with=(FRIEND,))
    assert client.delete("/api/vm/vm-1/shared-users/leave", headers=token_for(seed, OWNER)).status_code == 400
    assert client.delete("/api/vm/vm-1/shared-users/leave", headers=token_for(seed, FRIEND)).status_code == 200
    assert client.delete("/api/vm/vm-1/shared-users/leave", headers=token_for(seed, FRIEND)).status_code == 404


def test_remove_shared_user(client, seed):
    """S-07"""
    add_vm(seed, "vm-1", shared_with=(FRIEND,))
    r = client.delete("/api/vm/vm-1/shared-users/friend@example.com", headers=token_for(seed, STRANGER))
    assert r.status_code == 403
    r = client.delete("/api/vm/vm-1/shared-users/friend@example.com", headers=token_for(seed, OWNER))
    assert r.status_code == 200


def test_list_shared_users(client, seed):
    """S-08"""
    add_vm(seed, "vm-1", shared_with=(FRIEND,))
    r = client.get("/api/vm/vm-1/shared-users", headers=token_for(seed, FRIEND))
    assert r.status_code == 200
    body = r.json()
    assert body["admin"] == {"username": "owner", "email": "owner@example.com", "is_me": False}
    assert body["shared_users"][0]["email"] == "friend@example.com" and body["shared_users"][0]["is_me"]
    assert client.get("/api/vm/vm-1/shared-users", headers=token_for(seed, STRANGER)).status_code == 403


def test_admin_transfer_flow(client, seed, fakes):
    """S-09"""
    add_vm(seed, "vm-1")
    r = client.post("/api/vm/vm-1/admin/change-request", params={"new_admin_email": "friend@example.com"},
                    headers=token_for(seed, OWNER))
    assert r.status_code == 200
    assert fakes.publisher.of("admin_req")[0][0] == FRIEND
    code = fakes.email.last_code_for("friend@example.com")
    r = client.post("/api/vm/vm-1/admin/verify", params={"code": code}, headers=token_for(seed, STRANGER))
    assert r.status_code == 403
    r = client.post("/api/vm/vm-1/admin/verify", params={"code": code}, headers=token_for(seed, FRIEND))
    assert r.status_code == 200
    with seed.web_db.session() as s:
        assert s.get(VirtualMachine, "vm-1").owner_id == FRIEND


def test_admin_transfer_reject_and_duplicate(client, seed):
    """S-10"""
    add_vm(seed, "vm-1")
    params = {"new_admin_email": "friend@example.com"}
    client.post("/api/vm/vm-1/admin/change-request", params=params, headers=token_for(seed, OWNER))
    r = client.post("/api/vm/vm-1/admin/change-request", params=params, headers=token_for(seed, OWNER))
    assert r.status_code == 400
    r = client.patch("/api/vm/vm-1/admin/reject", headers=token_for(seed, FRIEND))
    assert r.status_code == 200
    r = client.get("/api/vm/vm-1/admin/change-request", headers=token_for(seed, OWNER))
    assert r.json()["status"] == "rejected"


def test_invitation_list(client, seed):
    """S-11"""
    add_vm(seed, "vm-1")
    add_vm(seed, "vm-2", name="second")
    invite(client, seed)
    client.post("/api/vm/vm-2/admin/change-request", params={"new_admin_email": "friend@example.com"},
                headers=token_for(seed, OWNER))
    r = client.get("/api/vm/shared-users/invitations", headers=token_for(seed, FRIEND))
    kinds = sorted(p["request_type"] for p in r.json()["pending_requests"])
    assert kinds == ["admin_change_request", "shared_user_invitation"]
