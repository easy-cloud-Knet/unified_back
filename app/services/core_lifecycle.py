"""Core 수명주기: 연결(가입) · 끊김 · 재연결 판정 · 삭제 (07-core-lifecycle.md).

회의 결정
  1. Core 설치 마지막에 백의 connect API 호출 (가입 토큰)
  2. Core가 다시 켜지면 같은 API 호출 → 이미 연결됐던 Core이고 VM이 우리가 잃어버린 VM이면 그대로 재연결,
     아니면 신규. Core가 꺼지면 VM을 `disconnected`(켤 수 없음)로 바꾸고 관리자에게 알림
  3. Core 삭제 요청(Core 자동 또는 관리자) → 관리자에게 VM 삭제/마이그레이션 질의. 마이그레이션은 미지원
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import secrets
from dataclasses import dataclass, field

from app.clients.core import CoreError, CoreGateway, CoreGatewayFactory
from app.db.models_web import CoreHost, VirtualMachine
from app.domain.enums import CoreStatus, HookStatus, LibvirtState, VmState
from app.domain.errors import (
    AuthenticationError,
    ConflictError,
    InvalidRequestError,
    JobInProgressError,
    NotFoundError,
    NotSupportedError,
    ServiceUnavailableError,
    UpstreamError,
)
from app.config import Settings
from app.infra.clock import Clock
from app.infra.events import EventPublisher
from app.infra.lock import DistributedLock
from app.infra.vm_state import VmListCache, VmStateStore
from app.repositories.uow import UnitOfWork, UnitOfWorkFactory
from app.services.admin import AdminNotifier
from app.services.vm_commands import VmCommandService
from app.workers.queues import CoreQueueRegistry

log = logging.getLogger(__name__)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


# ---------------------------------------------------------------- 값 객체
@dataclass(frozen=True)
class ConnectRequest:
    machine_id: str
    address: str
    hostname: str | None = None
    vms: list[str] | None = None        # None 이면 백이 Core에 물어본다


@dataclass
class ConnectResult:
    core_id: str
    core_token: str
    result: str                         # new | reconnected | adopted
    events_url: str
    callback_url: str
    restored: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    unknown: list[str] = field(default_factory=list)


@dataclass
class Reconciliation:
    """재연결 때 잃어버린 VM 복구 결과."""
    restored: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    unknown: list[str] = field(default_factory=list)
    changes: list[tuple[str, str, str]] = field(default_factory=list)   # (vm_id, state, reason)


@dataclass
class DecisionResult:
    core_id: str
    action: str
    deleting: list[str]
    skipped: list[str]


class CoreVmSet:
    """Core가 보고한 VM 목록. 상태는 모를 수도 있다 (connect 요청의 vms 는 UUID 만 담음)."""

    def __init__(self, ids: set[str], states: dict[str, int] | None = None):
        self.ids, self.states = ids, states or {}

    @classmethod
    def from_status_list(cls, status: dict[str, int]) -> "CoreVmSet":
        return cls(set(status), dict(status))


class ReconnectPolicy:
    """용준 안: lost(끊긴 VM)가 없거나, lost 와 Core가 보고한 VM이 하나라도 겹치면 같은 Core."""

    @staticmethod
    def same_core(lost: set[str], reported: set[str]) -> bool:
        return not lost or bool(lost & reported)


class CapacityReader:
    """statusHost 0/1/2 → (vcpu, mem_gib, disk_gib)."""

    @staticmethod
    def read(core: CoreGateway) -> tuple[int, int, int]:
        cpu, mem, disk = (core.status_host(t) for t in (0, 1, 2))
        return int(cpu["vcpu_status"]["total"]), int(mem["total_gb"]), int(disk["total_gb"])


# ---------------------------------------------------------------- 서비스
class CoreLifecycleService:
    CONNECT_TIMEOUT = 10
    MISMATCH_ALERT_TTL = 3600

    def __init__(self, settings: Settings, uow_factory: UnitOfWorkFactory, cores: CoreGatewayFactory,
                 states: VmStateStore, publisher: EventPublisher, list_cache: VmListCache,
                 notifier: AdminNotifier, queues: CoreQueueRegistry, vm_commands: VmCommandService,
                 lock: DistributedLock, clock: Clock):
        self._settings, self._uow, self._cores, self._states = settings, uow_factory, cores, states
        self._publisher, self._cache, self._notifier, self._queues = publisher, list_cache, notifier, queues
        self._vm_commands, self._lock, self._clock = vm_commands, lock, clock

    # ============================================================ 1. 연결 / 재연결
    def connect(self, join_token: str | None, req: ConnectRequest) -> ConnectResult:
        self.check_join_token(join_token)
        if not req.machine_id.strip() or not req.address.strip():
            raise InvalidRequestError("machine_id and address are required")
        reported = self._reported_vms(req)
        token = secrets.token_urlsafe(32)
        replaced_id: str | None = None
        with self._uow() as uow:
            host, result = self._find_existing(uow, req)
            recon = Reconciliation()
            if host is not None:
                lost = {v.vm_id for v in uow.vms.on_core(host.id) if v.state == VmState.DISCONNECTED.value}
                if not ReconnectPolicy.same_core(lost, reported.ids):
                    replaced_id, host.machine_id = host.id, None       # 잃어버린 Core가 아님 → 신규로 취급
                    uow.web.flush()
                    host = None
            if host is None:
                host, result = self._new_host(uow, req), "new"
            else:
                reported = self._with_states(host, reported, lost)
                recon = self._reconcile(uow, host, reported)
            self._bind(host, req, token)
            core_id = host.id
            uow.commit()
        self._after_vm_changes(recon.changes)
        self._refresh_capacity(core_id)
        self._queues.ensure([core_id])
        self._announce_connect(core_id, result, recon, replaced_id)
        base = self._settings.internal_public_url.rstrip("/")
        return ConnectResult(core_id, token, result, f"{base}/internal/core-events", f"{base}/vm/redis",
                             sorted(recon.restored), sorted(recon.missing), sorted(recon.unknown))

    def check_join_token(self, join_token: str | None) -> None:
        expected = self._settings.core_join_token
        if not expected:
            raise ServiceUnavailableError("core join is not configured (CORE_JOIN_TOKEN)")
        if not join_token or not hmac.compare_digest(join_token, expected):
            raise AuthenticationError("invalid join token")

    def _reported_vms(self, req: ConnectRequest) -> CoreVmSet:
        if req.vms is not None:
            return CoreVmSet({str(v) for v in req.vms})
        try:
            status = self._cores.for_address(req.address, read_timeout=self.CONNECT_TIMEOUT).all_uuid_status_list()
        except CoreError as e:
            raise UpstreamError(f"cannot reach core at {req.address}: {e}") from e
        return CoreVmSet.from_status_list(status)

    def _with_states(self, host: CoreHost, reported: CoreVmSet, lost: set[str]) -> CoreVmSet:
        """복구할 VM의 실제 전원 상태가 필요하면 Core에 물어본다 (못 물어보면 stopped 로 둔다)."""
        if reported.states or not (lost & reported.ids):
            return reported
        try:
            status = self._cores.for_address(host.address, read_timeout=self.CONNECT_TIMEOUT).all_uuid_status_list()
            return CoreVmSet(reported.ids, status)
        except CoreError as e:
            log.warning("connect %s: status list unavailable, restoring as stopped: %s", host.id, e)
            return reported

    @staticmethod
    def _find_existing(uow: UnitOfWork, req: ConnectRequest) -> tuple[CoreHost | None, str]:
        host = uow.cores.by_machine_id_for_update(req.machine_id)
        if host is not None and host.status == CoreStatus.REMOVED.value:
            host.machine_id = None            # 삭제된 Core가 다시 설치됨 → 신규
            uow.web.flush()
            host = None
        if host is not None:
            return host, "reconnected"
        host = uow.cores.unbound_by_address_for_update(req.address)
        return (host, "adopted") if host is not None else (None, "new")

    @staticmethod
    def _new_host(uow: UnitOfWork, req: ConnectRequest) -> CoreHost:
        core_id, idx = uow.cores.next_identity()
        host = CoreHost(id=core_id, idx=idx, address=req.address, is_alive=False, fail_count=0, reserved_vcpu=0,
                        reserved_mem_gib=0, reserved_disk_gib=0, status=CoreStatus.ACTIVE.value)
        uow.cores.add(host)
        return host

    def _bind(self, host: CoreHost, req: ConnectRequest, token: str) -> None:
        now = self._clock.now()
        host.machine_id, host.address, host.token_hash = req.machine_id, req.address, hash_token(token)
        host.hostname = req.hostname or host.hostname
        host.connected_at = host.last_seen_at = now
        host.fail_count = 0
        if host.status != CoreStatus.DECOMMISSIONING.value:   # 삭제 진행 중 재부팅이면 삭제 상태 유지
            host.status, host.is_alive, host.disconnected_at = CoreStatus.ACTIVE.value, True, None

    def _reconcile(self, uow: UnitOfWork, host: CoreHost, reported: CoreVmSet) -> Reconciliation:
        recon = Reconciliation()
        vms = uow.vms.on_core(host.id)
        ts = self._clock.timestamp()
        for vm in vms:
            if vm.state != VmState.DISCONNECTED.value:
                continue
            if vm.vm_id in reported.ids:
                libvirt = reported.states.get(vm.vm_id)
                new_state = VmState.RUNNING if libvirt == LibvirtState.RUNNING else VmState.STOPPED
                vm.state, vm.error = new_state.value, None
                status = HookStatus.from_libvirt(libvirt) if libvirt is not None else None
                if status:
                    self._states.apply_status(vm.vm_id, status, ts)
                recon.restored.append(vm.vm_id)
                recon.changes.append((vm.vm_id, new_state.value, "core reconnected"))
            else:
                vm.state, vm.error = VmState.FAILED.value, "not found on core after reconnect"
                recon.missing.append(vm.vm_id)
                recon.changes.append((vm.vm_id, VmState.FAILED.value, "not found on core after reconnect"))
        recon.unknown = sorted(reported.ids - {v.vm_id for v in vms})
        return recon

    def _announce_connect(self, core_id: str, result: str, recon: Reconciliation, replaced_id: str | None) -> None:
        if replaced_id:
            self._notifier.notify("replaced", replaced_id,
                                  f"machine reconnected with different VMs; registered as new core {core_id}. "
                                  f"Old core {replaced_id} stays disconnected and should be decommissioned.",
                                  new_core_id=core_id)
        kind = "connected" if result == "new" else "reconnected"
        self._notifier.notify(kind, core_id, f"core {result}", restored=len(recon.restored),
                              missing=recon.missing, unknown=recon.unknown)

    def _refresh_capacity(self, core_id: str) -> None:
        try:
            totals = CapacityReader.read(self._cores.for_core(core_id, read_timeout=5))
        except (CoreError, KeyError, TypeError, ValueError) as e:
            log.warning("capacity refresh for %s failed (beat will retry): %s", core_id, e)
            return
        with self._uow() as uow:
            host = uow.cores.get_for_update(core_id)
            host.total_vcpu, host.total_mem_gib, host.total_disk_gib = totals
            uow.commit()

    # ============================================================ 2. 끊김 / heartbeat 복구
    def mark_disconnected(self, core_id: str) -> None:
        with self._uow() as uow:
            host = uow.cores.get_for_update(core_id)
            if host is None or host.status != CoreStatus.ACTIVE.value:
                return
            host.status, host.is_alive, host.disconnected_at = CoreStatus.DISCONNECTED.value, False, self._clock.now()
            changes = []
            for vm in uow.vms.on_core(core_id):
                if vm.state in (VmState.RUNNING.value, VmState.STOPPED.value):
                    vm.state = VmState.DISCONNECTED.value
                    changes.append((vm.vm_id, VmState.DISCONNECTED.value, "core disconnected"))
            uow.commit()
        self._after_vm_changes(changes)
        self._notifier.notify("disconnected", core_id,
                              f"core stopped responding; {len(changes)} VM(s) marked disconnected",
                              vm_count=len(changes))

    def recover_by_heartbeat(self, core_id: str, core: CoreGateway) -> bool:
        """끊긴 Core가 상태 확인에 다시 응답할 때: connect 와 같은 VM 대조를 거쳐 재연결한다."""
        reported = CoreVmSet.from_status_list(core.all_uuid_status_list())
        with self._uow() as uow:
            host = uow.cores.get_for_update(core_id)
            if host is None or host.status != CoreStatus.DISCONNECTED.value:
                return False
            lost = {v.vm_id for v in uow.vms.on_core(core_id) if v.state == VmState.DISCONNECTED.value}
            if not ReconnectPolicy.same_core(lost, reported.ids):
                uow.rollback()
                if self._lock.acquire(f"alert:mismatch:{core_id}", self.MISMATCH_ALERT_TTL):
                    self._notifier.notify("mismatch", core_id,
                                          "core answers again but reports none of its lost VMs; kept disconnected",
                                          reported=sorted(reported.ids)[:20])
                return False
            recon = self._reconcile(uow, host, reported)
            now = self._clock.now()
            host.status, host.is_alive, host.fail_count = CoreStatus.ACTIVE.value, True, 0
            host.disconnected_at, host.last_seen_at = None, now
            uow.commit()
        self._after_vm_changes(recon.changes)
        self._notifier.notify("reconnected", core_id, "core answers again (heartbeat)",
                              restored=len(recon.restored), missing=recon.missing, unknown=recon.unknown)
        return True

    # ============================================================ 3. 삭제
    def request_decommission(self, core_id: str, requested_by: str, reason: str | None) -> CoreHost:
        with self._uow() as uow:
            host = self._existing(uow, core_id)
            if host.status == CoreStatus.DECOMMISSIONING.value:
                return host                      # 같은 요청 반복 (Core 스크립트 재시도) 은 무시
            host.status, host.is_alive = CoreStatus.DECOMMISSIONING.value, False
            host.decommission_requested_at = self._clock.now()
            host.decommission_requested_by, host.decommission_reason = requested_by, (reason or None)
            vm_count = len(uow.vms.on_core(core_id))
            uow.commit()
            uow.web.refresh(host)
            uow.web.expunge(host)
        self._notifier.notify(
            "decommission_requested", core_id,
            f"decommission requested by {requested_by}" + (f" ({reason})" if reason else "")
            + f". {vm_count} VM(s) on this core: choose 'delete_vms' to delete them or 'migrate' to migrate them.",
            vm_count=vm_count, requested_by=requested_by)
        return host

    def decide(self, core_id: str, admin_id: str, action: str) -> DecisionResult:
        if action not in ("delete_vms", "migrate"):
            raise InvalidRequestError("action must be 'delete_vms' or 'migrate'")
        with self._uow() as uow:
            host = self._existing(uow, core_id)
            if host.status != CoreStatus.DECOMMISSIONING.value:
                raise ConflictError("no pending decommission request")
            vm_ids = [v.vm_id for v in uow.vms.on_core(core_id)]
        if action == "migrate":
            raise NotSupportedError("VM migration is not supported yet (snapshot not implemented)")
        deleting, skipped = [], []
        for vm_id in vm_ids:
            try:
                self._vm_commands.request_delete(admin_id, vm_id, as_admin=True)
                deleting.append(vm_id)
            except (JobInProgressError, ConflictError):
                skipped.append(vm_id)
        self._after_vm_changes([(v, VmState.DELETING.value, "core decommission") for v in deleting])
        if not deleting and not skipped:
            self.finish_if_empty(core_id)
        return DecisionResult(core_id, action, deleting, skipped)

    def cancel_decommission(self, core_id: str) -> str:
        with self._uow() as uow:
            host = self._existing(uow, core_id)
            if host.status != CoreStatus.DECOMMISSIONING.value:
                raise ConflictError("no pending decommission request")
            reachable = self._reachable(core_id)
            host.status = CoreStatus.ACTIVE.value
            host.is_alive = reachable
            host.decommission_requested_at = host.decommission_requested_by = host.decommission_reason = None
            if reachable:
                host.fail_count = 0
            uow.commit()
        if not reachable:
            self.mark_disconnected(core_id)
        return (CoreStatus.ACTIVE if reachable else CoreStatus.DISCONNECTED).value

    def finish_if_empty(self, core_id: str) -> bool:
        """삭제 결정 후 마지막 VM이 지워지면 Core를 removed 로 바꾼다."""
        with self._uow() as uow:
            host = uow.cores.get_for_update(core_id)
            if host is None or host.status != CoreStatus.DECOMMISSIONING.value or uow.vms.on_core(core_id):
                return False
            host.status, host.is_alive, host.token_hash = CoreStatus.REMOVED.value, False, None
            uow.commit()
        self._queues.drop(core_id)
        self._notifier.notify("removed", core_id, "all VMs deleted; core removed")
        return True

    def is_decommissioning(self, core_id: str) -> bool:
        with self._uow() as uow:
            host = uow.cores.get(core_id)
            return host is not None and host.status == CoreStatus.DECOMMISSIONING.value

    # ============================================================ 공통
    @staticmethod
    def _existing(uow: UnitOfWork, core_id: str) -> CoreHost:
        host = uow.cores.get_for_update(core_id)
        if host is None or host.status == CoreStatus.REMOVED.value:
            raise NotFoundError("Core not found")
        return host

    def _reachable(self, core_id: str) -> bool:
        try:
            self._cores.for_core(core_id, read_timeout=5).status_host(0)
            return True
        except (CoreError, KeyError):
            return False

    def _after_vm_changes(self, changes: list[tuple[str, str, str]]) -> None:
        """VM 상태가 바뀐 뒤 (commit 후): 목록 캐시 무효화 + 구성원에게 vm.state."""
        if not changes:
            return
        with self._uow() as uow:
            audiences = {vm_id: uow.vms.audience(vm_id) for vm_id, _, _ in changes}
        self._cache.invalidate(sorted({u for a in audiences.values() for u in a}))
        for vm_id, state, reason in changes:
            self._publisher.publish_many(audiences[vm_id], "vm.state",
                                         {"vm_uuid": vm_id, "state": state, "reason": reason})


class CoreTokenAuthenticator:
    """X-Core-Token 검사 (07장 3.3). Core 발급 토큰이면 core_id, 공용 토큰이면 None."""

    def __init__(self, uow_factory: UnitOfWorkFactory, shared_token: str):
        self._uow, self._shared = uow_factory, shared_token

    def authenticate(self, token: str | None) -> str | None:
        if token:
            with self._uow() as uow:
                host = uow.cores.by_token_hash(hash_token(token))
                if host is not None:
                    return host.id
        if self._shared:
            if token and hmac.compare_digest(token, self._shared):
                return None
            raise AuthenticationError("invalid core token")
        return None                              # 개발 모드: 토큰 미설정

    def require_core(self, token: str | None) -> str:
        core_id = self.authenticate(token) if token else None
        if core_id is None:
            raise AuthenticationError("core token required")
        return core_id


class CoreAdminService:
    """관리자 화면용 조회."""

    def __init__(self, settings: Settings, uow_factory: UnitOfWorkFactory):
        self._settings, self._uow = settings, uow_factory

    def list_cores(self) -> list[dict]:
        with self._uow() as uow:
            return [self._row(h, uow.vms.state_counts(h.id)) for h in uow.cores.not_removed()]

    def join_info(self) -> dict:
        return {"join_url": self._settings.core_join_url, "join_token": self._settings.core_join_token}

    @staticmethod
    def _iso(dt) -> str | None:
        return dt.isoformat() if dt else None

    def _row(self, h: CoreHost, counts: dict[str, int]) -> dict:
        decommission = None
        if h.status == CoreStatus.DECOMMISSIONING.value:
            decommission = {"requested_at": self._iso(h.decommission_requested_at),
                            "requested_by": h.decommission_requested_by, "reason": h.decommission_reason}
        return {
            "core_id": h.id, "idx": h.idx, "hostname": h.hostname, "address": h.address, "status": h.status,
            "is_alive": bool(h.is_alive), "fail_count": h.fail_count, "last_seen_at": self._iso(h.last_seen_at),
            "connected_at": self._iso(h.connected_at), "disconnected_at": self._iso(h.disconnected_at),
            "capacity": {
                "total": {"vcpu": h.total_vcpu, "mem_gib": h.total_mem_gib, "disk_gib": h.total_disk_gib},
                "reserved": {"vcpu": h.reserved_vcpu, "mem_gib": h.reserved_mem_gib,
                             "disk_gib": h.reserved_disk_gib},
            },
            "vm_counts": counts,
            "decommission": decommission,
        }
