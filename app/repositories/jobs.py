from __future__ import annotations

from datetime import datetime

from sqlalchemy import select

from app.db.models_web import CoreHost, VmJob
from app.domain.enums import CoreStatus, JobOp, JobState
from app.repositories.base import Repository

ACTIVE_STATES = (JobState.QUEUED.value, JobState.RUNNING.value, JobState.COMPENSATING.value)


class JobRepository(Repository):
    def get(self, job_id: str) -> VmJob | None:
        return self._s.get(VmJob, job_id)

    def get_for_update(self, job_id: str) -> VmJob | None:
        return self._s.scalar(select(VmJob).where(VmJob.id == job_id).with_for_update())

    def active_for_vm(self, vm_id: str) -> VmJob | None:
        return self._s.scalar(select(VmJob).where(VmJob.vm_uuid == vm_id, VmJob.state.in_(ACTIVE_STATES)).limit(1))

    def active_for_vms(self, vm_ids: list[str]) -> list[VmJob]:
        if not vm_ids:
            return []
        return list(self._s.scalars(select(VmJob).where(VmJob.vm_uuid.in_(vm_ids), VmJob.state.in_(ACTIVE_STATES))))

    def latest_for(self, vm_id: str, op: JobOp) -> VmJob | None:
        return self._s.scalar(select(VmJob).where(VmJob.vm_uuid == vm_id, VmJob.op == op.value)
                              .order_by(VmJob.created_at.desc(), VmJob.id.desc()).limit(1))

    def queued_before(self, cutoff: datetime) -> list[VmJob]:
        return list(self._s.scalars(select(VmJob).where(VmJob.state == JobState.QUEUED.value,
                                                        VmJob.updated_at < cutoff)))


class CoreHostRepository(Repository):
    def get(self, core_id: str) -> CoreHost | None:
        return self._s.get(CoreHost, core_id)

    def get_for_update(self, core_id: str) -> CoreHost | None:
        return self._s.scalar(select(CoreHost).where(CoreHost.id == core_id).with_for_update())

    def alive_for_update(self) -> list[CoreHost]:
        """새 VM을 배치할 수 있는 Core: 응답 중이고 active."""
        return list(self._s.scalars(select(CoreHost).where(CoreHost.is_alive.is_(True),
                                                           CoreHost.status == CoreStatus.ACTIVE.value)
                                    .order_by(CoreHost.idx).with_for_update()))

    def all(self) -> list[CoreHost]:
        return list(self._s.scalars(select(CoreHost).order_by(CoreHost.idx)))

    def not_removed(self) -> list[CoreHost]:
        return list(self._s.scalars(select(CoreHost).where(CoreHost.status != CoreStatus.REMOVED.value)
                                    .order_by(CoreHost.idx)))

    def by_machine_id_for_update(self, machine_id: str) -> CoreHost | None:
        return self._s.scalar(select(CoreHost).where(CoreHost.machine_id == machine_id).with_for_update())

    def unbound_by_address_for_update(self, address: str) -> CoreHost | None:
        """CORES 로 미리 등록돼 machine_id 가 없는 Core."""
        return self._s.scalar(select(CoreHost).where(CoreHost.address == address, CoreHost.machine_id.is_(None),
                                                     CoreHost.status != CoreStatus.REMOVED.value).with_for_update())

    def by_token_hash(self, token_hash: str) -> CoreHost | None:
        return self._s.scalar(select(CoreHost).where(CoreHost.token_hash == token_hash,
                                                     CoreHost.status != CoreStatus.REMOVED.value))

    def next_identity(self) -> tuple[str, int]:
        """새 Core의 (id, idx). id 는 coreN, idx 는 inst_loc.core 와 대응하는 다음 정수."""
        hosts = self.all()
        ids = {h.id for h in hosts}
        n = len(hosts) + 1
        while f"core{n}" in ids:
            n += 1
        return f"core{n}", max((h.idx for h in hosts), default=-1) + 1

    def ensure(self, core_id: str, idx: int, address: str) -> CoreHost:
        host = self.get(core_id)
        if host is None:
            host = CoreHost(id=core_id, idx=idx, address=address, is_alive=False, fail_count=0,
                            reserved_vcpu=0, reserved_mem_gib=0, reserved_disk_gib=0,
                            status=CoreStatus.ACTIVE.value)
            self.add(host)
        else:
            host.address = address
        return host
