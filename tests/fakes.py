"""테스트 더블 모음. 모든 외부 경계(ABC)를 메모리 구현으로 대체한다."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from app.clients.cms import CmsAllocation, CmsGateway
from app.clients.core import (
    CoreGateway,
    CoreGatewayFactory,
    CoreNotFoundError,
    CoreOperationError,
)
from app.clients.guacamole import GuacamoleProvisioner, GuacamoleTokenIssuer
from app.infra.clock import Clock
from app.infra.email import EmailSender
from app.infra.events import EventPublisher
from app.infra.ssh_keys import SshKeyGenerator, SshKeyPair
from app.workers.dispatcher import JobDispatcher
from app.workers.queues import CoreQueueRegistry


class FixedClock(Clock):
    def __init__(self, now: datetime | None = None):
        self._now = now or datetime(2026, 11, 23, 12, 0, 0)

    def now(self) -> datetime:
        return self._now

    def advance(self, **kwargs) -> None:
        self._now = self._now + timedelta(**kwargs)


class FakeCore(CoreGateway):
    """Core의 도메인 상태를 흉내내는 상태 기계.

    failures: 메서드 이름 -> 예외 목록. 호출할 때마다 앞에서 하나씩 꺼내 던진다.
    """

    def __init__(self):
        self.domains: dict[str, int] = {}
        self.calls: list[tuple[str, Any]] = []
        self.failures: dict[str, list[Exception]] = {}
        self.host_info: dict[int, dict] = {
            0: {"system_time": 1.0, "idle_time": 1.0, "usage_percent": 3.0,
                "vcpu_status": {"total": 16, "allocated": 2, "sleeping": 0, "idle": 14}},
            1: {"total_gb": 64, "used_gb": 8, "available_gb": 56, "used_percent": 12.5,
                "reservedmem": 0, "vcpu_status": {"total": 0, "allocated": 0, "sleeping": 0, "idle": 0}},
            2: {"total_gb": 500, "used_gb": 100, "free_gb": 400, "used_percent": 20.0,
                "vcpu_status": {"total": 0, "allocated": 0, "sleeping": 0, "idle": 0}},
        }

    def fail(self, method: str, *errors: Exception) -> None:
        self.failures.setdefault(method, []).extend(errors)

    def _maybe_fail(self, method: str) -> None:
        queue = self.failures.get(method)
        if queue:
            raise queue.pop(0)

    def create_vm(self, payload: dict) -> dict:
        self.calls.append(("create_vm", payload))
        self._maybe_fail("create_vm")
        self.domains[payload["uuid"]] = 1
        return {"message": "CreateVm operation success"}

    def boot_vm(self, uuid: str) -> dict:
        self.calls.append(("boot_vm", uuid))
        self._maybe_fail("boot_vm")
        if uuid not in self.domains:
            raise CoreNotFoundError(500, "Domain Not Found", "")
        if self.domains[uuid] == 1:
            raise CoreOperationError(500, "error Generating Domain", "already running")
        self.domains[uuid] = 1
        return {"message": "BootVM operation success"}

    def force_shutdown_vm(self, uuid: str) -> dict:
        self.calls.append(("force_shutdown_vm", uuid))
        self._maybe_fail("force_shutdown_vm")
        if uuid not in self.domains:
            raise CoreNotFoundError(500, "Domain Not Found", "")
        if self.domains[uuid] != 1:
            raise CoreOperationError(500, "failed in Deleting domain", "already off")
        self.domains[uuid] = 5
        return {"message": "domain number of, Force Shutdown VM operation success"}

    def delete_vm(self, uuid: str, delete_type: int = 0) -> dict:
        self.calls.append(("delete_vm", (uuid, delete_type)))
        self._maybe_fail("delete_vm")
        if uuid not in self.domains:
            raise CoreNotFoundError(500, "Domain Not Found", "")
        del self.domains[uuid]
        return {"message": "Deleting Vm operation success"}

    def status_vm(self, uuid: str, data_type: int = 0) -> dict:
        self.calls.append(("status_vm", (uuid, data_type)))
        self._maybe_fail("status_vm")
        if uuid not in self.domains:
            raise CoreNotFoundError(500, "Domain Not Found", "")
        if data_type == 0:
            return {"currentState": self.domains[uuid], "uuid": uuid}
        return {"state": self.domains[uuid], "maxMem": 4194304, "mem": 4194304, "vcpu": 2, "cpuTime": 1}

    def status_host(self, data_type: int) -> dict:
        self.calls.append(("status_host", data_type))
        self._maybe_fail("status_host")
        return self.host_info[data_type]

    def vm_all_info(self) -> Any:
        return {}

    def all_uuids(self) -> list[str]:
        return list(self.domains)

    def all_uuid_status_list(self) -> dict[str, int]:
        self.calls.append(("all_uuid_status_list", None))
        self._maybe_fail("all_uuid_status_list")
        return dict(self.domains)

    def metrics(self) -> str:
        return ""


class FakeCoreFactory(CoreGatewayFactory):
    """core_id 또는 주소로 FakeCore를 돌려준다. 주소로 만든 Core는 연결 후 core_id로도 같은 객체가 나온다."""

    def __init__(self):
        self.cores: dict[str, FakeCore] = {}
        self.by_address: dict[str, FakeCore] = {}

    def for_core(self, core_id: str, read_timeout: float | None = None) -> FakeCore:
        return self.cores.setdefault(core_id, FakeCore())

    def for_address(self, address: str, read_timeout: float | None = None) -> FakeCore:
        return self.by_address.setdefault(address, FakeCore())

    def bind(self, core_id: str, address: str) -> None:
        self.cores[core_id] = self.for_address(address)


class FakeCms(CmsGateway):
    def __init__(self):
        self.allocated: dict[str, CmsAllocation] = {}
        self.released: list[str] = []
        self.requests: list[str] = []
        self.failures: list[Exception] = []
        self._counter = 10

    def allocate(self, subnet: str) -> CmsAllocation:
        self.requests.append(subnet)
        if self.failures:
            raise self.failures.pop(0)
        self._counter += 1
        alloc = CmsAllocation(ip=f"{subnet}{self._counter}", mac_addr=f"52:54:00:00:00:{self._counter:02x}",
                              sdn_uuid=f"sdn-{self._counter}")
        self.allocated[alloc.ip] = alloc
        return alloc

    def release(self, ip: str) -> None:
        self.released.append(ip)
        self.allocated.pop(ip, None)


class FakeGuacProvisioner(GuacamoleProvisioner):
    def __init__(self):
        self.configured: dict[str, dict] = {}
        self.cleaned: list[str] = []

    def configure(self, username: str, uuid: str, ip: str, private_key: str) -> str:
        self.configured[uuid] = {"username": username, "ip": ip, "private_key": private_key}
        return "guacpass1234"

    def cleanup(self, uuid: str) -> None:
        self.cleaned.append(uuid)
        self.configured.pop(uuid, None)


class FakeGuacTokenIssuer(GuacamoleTokenIssuer):
    def __init__(self):
        self.calls: list[tuple[str, str]] = []

    def issue(self, username: str, password: str) -> str:
        self.calls.append((username, password))
        return "guac-token-abc"


class RecordingPublisher(EventPublisher):
    def __init__(self):
        self.events: list[tuple[str, str, dict]] = []

    def publish(self, user_id: str, event: str, data: dict) -> None:
        self.events.append((user_id, event, data))

    def of(self, event: str) -> list[tuple[str, dict]]:
        return [(u, d) for u, e, d in self.events if e == event]


@dataclass
class DispatchedJob:
    job_id: str
    op: str
    core_id: str


class RecordingDispatcher(JobDispatcher):
    def __init__(self):
        self.dispatched: list[DispatchedJob] = []
        self.fail_next = False

    def dispatch(self, job_id: str, op: str, core_id: str) -> None:
        if self.fail_next:
            self.fail_next = False
            raise ConnectionError("broker down")
        self.dispatched.append(DispatchedJob(job_id, op, core_id))


class FakeEmailSender(EmailSender):
    def __init__(self):
        self.sent: list[tuple[str, str]] = []

        self.notices: list[tuple[str, str, str]] = []

    def send_verification_code(self, email: str, code: str) -> None:
        self.sent.append((email, code))

    def send_notice(self, email: str, subject: str, body: str) -> None:
        self.notices.append((email, subject, body))

    def last_code_for(self, email: str) -> str:
        return [c for e, c in self.sent if e == email][-1]


class RecordingQueueRegistry(CoreQueueRegistry):
    def __init__(self):
        self.ensured: list[str] = []
        self.dropped: list[str] = []

    def ensure(self, core_ids) -> None:
        self.ensured.extend(core_ids)

    def drop(self, core_id: str) -> None:
        self.dropped.append(core_id)


class FakeKeyGenerator(SshKeyGenerator):
    def generate(self) -> SshKeyPair:
        return SshKeyPair(private_key_pem="-----BEGIN RSA PRIVATE KEY-----\nFAKE\n-----END RSA PRIVATE KEY-----\n",
                          public_key_openssh="ssh-rsa AAAAFAKE")


@dataclass
class Fakes:
    core_factory: FakeCoreFactory = field(default_factory=FakeCoreFactory)
    cms: FakeCms = field(default_factory=FakeCms)
    guac: FakeGuacProvisioner = field(default_factory=FakeGuacProvisioner)
    guac_tokens: FakeGuacTokenIssuer = field(default_factory=FakeGuacTokenIssuer)
    publisher: RecordingPublisher = field(default_factory=RecordingPublisher)
    dispatcher: RecordingDispatcher = field(default_factory=RecordingDispatcher)
    email: FakeEmailSender = field(default_factory=FakeEmailSender)
    keygen: FakeKeyGenerator = field(default_factory=FakeKeyGenerator)
    queues: RecordingQueueRegistry = field(default_factory=RecordingQueueRegistry)
    clock: FixedClock = field(default_factory=FixedClock)

    @property
    def core(self) -> FakeCore:
        return self.core_factory.for_core("core1")
