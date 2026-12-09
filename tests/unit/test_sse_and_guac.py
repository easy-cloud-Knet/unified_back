"""2.11 SSE (E-01~E-04), 2.12 Guacamole DB (G-02, G-03)"""
import asyncio
import json

import fakeredis
import pytest
from sqlalchemy import select

from app.clients.guacamole import GuacamoleDbProvisioner
from app.db.database import Database
from app.db.models_guac import GuacBase, GuacConnection, GuacConnectionParameter, GuacEntity, GuacUser
from app.infra.events import RedisEventPublisher
from app.services.event_stream import EventStreamService
from tests.conftest import add_vm


def parse(chunk: str) -> dict:
    out = {}
    for line in chunk.strip().splitlines():
        k, _, v = line.partition(": ")
        out[k] = v
    return out


@pytest.fixture
def server():
    return fakeredis.FakeServer()


def test_stream_snapshot_message_and_ping(seed, server):
    """E-01, E-02, E-03"""
    add_vm(seed, "vm-1")
    async_redis = fakeredis.aioredis.FakeRedis(server=server, decode_responses=True)
    sync_redis = fakeredis.FakeRedis(server=server, decode_responses=True)
    svc = EventStreamService(async_redis, seed.event_snapshot, ping_interval=0.2)

    async def run():
        disconnected = {"v": False}

        async def is_disconnected():
            return disconnected["v"]

        gen = svc.stream("u-owner", is_disconnected)
        first = await gen.__anext__()
        RedisEventPublisher(sync_redis).publish("u-owner", "vm.job", {"job_id": "j1", "state": "succeeded"})
        second = await gen.__anext__()
        third = await gen.__anext__()
        disconnected["v"] = True
        await gen.aclose()
        return first, second, third

    first, second, third = asyncio.run(run())
    snap = parse(first)
    assert snap["retry"] == "3000" and snap["event"] == "snapshot"
    data = json.loads(snap["data"])
    assert [v["vm_id"] for v in data["vms"]] == ["vm-1"]
    assert "jobs" in data and "pending_requests" in data
    msg = parse(second)
    assert msg["event"] == "vm.job" and json.loads(msg["data"])["job_id"] == "j1"
    assert parse(third)["event"] == "ping"


def test_stream_requires_cookie(client):
    """E-04"""
    assert client.get("/api/events/stream").status_code == 401


@pytest.fixture
def guac_db():
    db = Database.in_memory()
    db.create_all(GuacBase)
    return db


def test_guac_configure_and_cleanup(guac_db):
    """G-02, G-03"""
    p = GuacamoleDbProvisioner(guac_db)
    pw = p.configure("doddle", "vm-1", "10.0.1.11", "PRIVATE")
    assert len(pw) == 12
    with guac_db.session() as s:
        ent = s.scalar(select(GuacEntity).where(GuacEntity.name == "vm-1"))
        user = s.scalar(select(GuacUser).where(GuacUser.entity_id == ent.entity_id))
        assert len(user.password_hash) == 32 and len(user.password_salt) == 32
        conn = s.scalar(select(GuacConnection).where(GuacConnection.connection_name == "vm-1-ssh"))
        params = {p.parameter_name: p.parameter_value for p in
                  s.scalars(select(GuacConnectionParameter).where(
                      GuacConnectionParameter.connection_id == conn.connection_id))}
        assert params == {"hostname": "10.0.1.11", "port": "22", "username": "doddle", "private-key": "PRIVATE"}
    # 재실행해도 중복 생성되지 않음
    p.configure("doddle", "vm-1", "10.0.1.11", "PRIVATE")
    with guac_db.session() as s:
        assert len(s.scalars(select(GuacConnection)).all()) == 1
    p.cleanup("vm-1")
    p.cleanup("vm-1")  # no-op
    with guac_db.session() as s:
        assert s.scalars(select(GuacEntity)).all() == []
        assert s.scalars(select(GuacConnection)).all() == []
