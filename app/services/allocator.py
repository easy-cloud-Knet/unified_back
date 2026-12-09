"""Core 자원 예약 (Control structure/resource_manager.go 의 경쟁 조건을 DB 행 잠금으로 해결)."""
from __future__ import annotations

from dataclasses import dataclass

from app.db.models_web import CoreHost
from app.domain.errors import NoCapacityError
from app.repositories.uow import UnitOfWork


@dataclass(frozen=True)
class ResourceSpec:
    vcpu: int
    mem_gib: int
    disk_gib: int


class ResourceAllocator:
    def __init__(self, vcpu_overcommit: float = 1.0):
        self._overcommit = vcpu_overcommit

    def free(self, host: CoreHost) -> ResourceSpec | None:
        if None in (host.total_vcpu, host.total_mem_gib, host.total_disk_gib):
            return None
        return ResourceSpec(int(host.total_vcpu * self._overcommit) - host.reserved_vcpu,
                            host.total_mem_gib - host.reserved_mem_gib,
                            host.total_disk_gib - host.reserved_disk_gib)

    def reserve(self, uow: UnitOfWork, spec: ResourceSpec) -> CoreHost:
        """여유가 충분한 alive Core 중 남는 메모리가 가장 큰 Core를 골라 예약한다 (호출 측이 commit)."""
        candidates = []
        for host in uow.cores.alive_for_update():
            free = self.free(host)
            if free and free.vcpu >= spec.vcpu and free.mem_gib >= spec.mem_gib and free.disk_gib >= spec.disk_gib:
                candidates.append((free.mem_gib, -host.idx, host))
        if not candidates:
            raise NoCapacityError()
        host = max(candidates, key=lambda c: (c[0], c[1]))[2]
        host.reserved_vcpu += spec.vcpu
        host.reserved_mem_gib += spec.mem_gib
        host.reserved_disk_gib += spec.disk_gib
        return host

    def release(self, uow: UnitOfWork, core_id: str, spec: ResourceSpec) -> None:
        host = uow.cores.get_for_update(core_id)
        if host is None:
            return
        host.reserved_vcpu = max(0, host.reserved_vcpu - spec.vcpu)
        host.reserved_mem_gib = max(0, host.reserved_mem_gib - spec.mem_gib)
        host.reserved_disk_gib = max(0, host.reserved_disk_gib - spec.disk_gib)
