from __future__ import annotations

import fakeredis
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.container import Container
from app.db.database import Database
from app.db.models_core import CoreBase, InstanceType, OsImage, SubnetRow
from app.db.models_guac import GuacBase
from app.db.models_web import CoreHost, User, VirtualMachine, VmSharedUser, WebBase
from app.domain.enums import VmState
from app.internal_main import create_internal_app
from app.main import create_app
from tests.fakes import Fakes


def make_settings(**overrides) -> Settings:
    base = dict(
        jwt_secret="test-secret",
        jwt_refresh_secret="test-refresh-secret",
        cores="core1=10.0.0.5:8080,core2=10.0.0.6:8080",
        core_event_token="hook-token",
        guac_public_url="https://doddle.kr/connect/",
        vm_default_password="Doddle1234",
        admin_emails="admin@example.com",
        core_join_token="join-secret",
        internal_public_url="http://10.0.0.2:8001",
    )
    base.update(overrides)
    return Settings(_env_file=None, **base)


@pytest.fixture
def fakes() -> Fakes:
    return Fakes()


@pytest.fixture
def settings() -> Settings:
    return make_settings()


@pytest.fixture
def container(settings, fakes) -> Container:
    web_db = Database.in_memory()
    core_db = Database.in_memory()
    guac_db = Database.in_memory()
    web_db.create_all(WebBase)
    core_db.create_all(CoreBase)
    guac_db.create_all(GuacBase)
    redis = fakeredis.FakeRedis(decode_responses=True)
    c = Container(
        settings,
        web_db=web_db,
        core_db=core_db,
        guac_db=guac_db,
        redis=redis,
        core_factory=fakes.core_factory,
        cms=fakes.cms,
        guac_provisioner=fakes.guac,
        guac_tokens=fakes.guac_tokens,
        publisher=fakes.publisher,
        dispatcher=fakes.dispatcher,
        email_sender=fakes.email,
        keygen=fakes.keygen,
        queue_registry=fakes.queues,
        clock=fakes.clock,
    )
    return c


@pytest.fixture
def seed(container):
    """기본 데이터: 사용자 3명, 인스턴스 타입·OS, Core 2대 (core1 여유 큼)."""
    hasher = container.password_hasher
    with container.web_db.session() as s:
        for uid, name in (("u-owner", "owner"), ("u-friend", "friend"), ("u-stranger", "stranger"),
                          ("u-admin", "admin")):
            s.add(User(id=uid, username=name, email=f"{name}@example.com", password=hasher.hash("pw1234")))
        s.add(CoreHost(id="core1", idx=0, address="10.0.0.5:8080", is_alive=True, total_vcpu=16,
                       total_mem_gib=64, total_disk_gib=500, status="active"))
        s.add(CoreHost(id="core2", idx=1, address="10.0.0.6:8080", is_alive=True, total_vcpu=8,
                       total_mem_gib=16, total_disk_gib=100, status="active"))
        s.commit()
    with container.core_db.session() as s:
        s.add(InstanceType(id=1, typename="small", vcpu=2, ram=4, disk=20))
        s.add(InstanceType(id=2, typename="huge", vcpu=64, ram=512, disk=4000))
        s.add(OsImage(id=1, name="ubuntu-24.04.qcow2"))
        s.add(SubnetRow(id=1, last_subnet="10.0.0.1"))
        s.commit()
    return container


def token_for(container: Container, user_id: str) -> dict:
    return {"Authorization": f"Bearer {container.tokens.create_access_token(user_id)}"}


@pytest.fixture
def client(seed) -> TestClient:
    return TestClient(create_app(seed))


@pytest.fixture
def internal_client(seed) -> TestClient:
    return TestClient(create_internal_app(seed))


def add_vm(container: Container, vm_id: str, owner: str = "u-owner", state: VmState = VmState.RUNNING,
           core_id: str = "core1", shared_with: tuple[str, ...] = (), name: str = "my-vm") -> None:
    with container.web_db.session() as s:
        s.add(VirtualMachine(vm_id=vm_id, owner_id=owner, vm_name=name, is_public=False, instance_type=1, os=1,
                             state=state.value, core_id=core_id, created_at=container.clock.now()))
        for uid in shared_with:
            s.add(VmSharedUser(vm_id=vm_id, user_id=uid, status="accepted", created_at=container.clock.now()))
        s.commit()
