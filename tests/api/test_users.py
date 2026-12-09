"""2.1 인증·사용자 (U-01 ~ U-09)"""
from tests.conftest import token_for


def register(client, username="alice", email="alice@example.com", password="secret"):
    return client.post("/api/users/register", json={"username": username, "email": email, "password": password})


def test_register_then_login(client):
    """U-01"""
    r = register(client)
    assert r.status_code == 200
    assert r.json()["msg"] == "User registered successfully"
    r = client.post("/api/users/login", json={"email": "alice@example.com", "password": "secret"})
    assert r.status_code == 200
    body = r.json()
    assert body["token_type"] == "bearer"
    assert body["access_token"] and body["refresh_token"]
    assert body["user"]["username"] == "alice"


def test_register_duplicate(client):
    """U-02"""
    register(client)
    assert register(client).status_code == 400


def test_login_unknown_email(client):
    """U-03"""
    r = client.post("/api/users/login", json={"email": "nobody@example.com", "password": "x"})
    assert r.status_code == 404


def test_login_wrong_password(client):
    """U-04"""
    register(client)
    r = client.post("/api/users/login", json={"email": "alice@example.com", "password": "wrong"})
    assert r.status_code == 401


def test_protected_requires_token(client):
    """U-05"""
    assert client.get("/api/vm/status").status_code == 401


def test_swagger_token(client):
    """U-06"""
    r = client.post("/api/users/token", data={"username": "owner@example.com", "password": "pw1234"})
    assert r.status_code == 200
    assert r.json()["token_type"] == "bearer"


def test_refresh_tokens(client, seed):
    """U-07"""
    login = client.post("/api/users/login", json={"email": "owner@example.com", "password": "pw1234"}).json()
    r = client.post("/api/users/refresh-access-token", params={"refresh_token": login["refresh_token"]})
    assert r.status_code == 200 and r.json()["access_token"]
    r = client.post("/api/users/refresh-token", params={"refresh_token": login["refresh_token"]})
    assert r.status_code == 200 and r.json()["refresh_token"]
    r = client.post("/api/users/refresh-access-token", params={"refresh_token": "garbage"})
    assert r.status_code == 401


def test_send_and_verify_code(client, fakes):
    """U-08"""
    assert client.post("/api/users/send-email", json={"email": "owner@example.com"}).status_code == 200
    code = fakes.email.last_code_for("owner@example.com")
    r = client.post("/api/users/verify-code", json={"email": "owner@example.com", "code": code})
    assert r.status_code == 200
    r = client.post("/api/users/verify-code", json={"email": "owner@example.com", "code": code})
    assert r.status_code == 400


def test_reset_password(client, fakes):
    """U-09"""
    client.post("/api/users/send-email", json={"email": "owner@example.com"})
    code = fakes.email.last_code_for("owner@example.com")
    r = client.post("/api/users/reset-password",
                    json={"email": "owner@example.com", "code": code, "new_password": "newpw"})
    assert r.status_code == 200
    r = client.post("/api/users/login", json={"email": "owner@example.com", "password": "newpw"})
    assert r.status_code == 200


def test_change_password_requires_auth_and_code(client, seed, fakes):
    client.post("/api/users/send-email", json={"email": "owner@example.com"})
    code = fakes.email.last_code_for("owner@example.com")
    r = client.post("/api/users/change-password", headers=token_for(seed, "u-owner"),
                    json={"email": "owner@example.com", "code": code, "new_password": "changed"})
    assert r.status_code == 200
    r = client.post("/api/users/login", json={"email": "owner@example.com", "password": "changed"})
    assert r.status_code == 200
