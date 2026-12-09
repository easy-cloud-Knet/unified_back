"""서브넷 계산과 신규 서브넷 할당 (Control pkg/network + service/network.go)."""
from __future__ import annotations

from app.clients.cms import CmsAllocation, CmsGateway
from app.infra.lock import DistributedLock
from app.repositories.uow import UnitOfWorkFactory


def next_subnet(last: str) -> str:
    """`10.0.0.1` → `10.0.1.` (세 번째 옥텟 +1, 255면 올림). Control FindSubnet과 같은 결과."""
    parts = [int(p) for p in last.split(".")[:3]]
    a, b, c = parts
    if c >= 255:
        if b >= 255:
            if a >= 255:
                raise ValueError("subnet space exhausted")
            a, b, c = a + 1, 0, 0
        else:
            b, c = b + 1, 0
    else:
        c += 1
    return f"{a}.{b}.{c}."


def subnet_of(ip: str) -> str:
    parts = ip.split(".")
    if len(parts) != 4:
        raise ValueError(f"invalid IP: {ip}")
    return ".".join(parts[:3]) + "."


class SubnetAllocator:
    """신규 서브넷은 전역 단일 값(`subnet.last_subnet`)이라 분산 락 안에서 계산·선점·CMS 호출을 한다."""

    LOCK_KEY = "lock:cms:subnet"

    def __init__(self, uow_factory: UnitOfWorkFactory, cms: CmsGateway, lock: DistributedLock):
        self._uow, self._cms, self._lock = uow_factory, cms, lock

    def allocate_new_subnet(self) -> CmsAllocation:
        with self._lock.hold(self.LOCK_KEY, ttl_seconds=30):
            with self._uow() as uow:
                previous = uow.subnets.last()
                subnet = next_subnet(previous)
                uow.subnets.set_last(subnet)
                uow.commit()
            try:
                allocation = self._cms.allocate(subnet)
            except Exception:
                with self._uow() as uow:
                    uow.subnets.set_last(previous)
                    uow.commit()
                raise
            with self._uow() as uow:
                uow.subnets.set_last(allocation.ip)  # Control과 같이 실제 IP로 정정
                uow.commit()
            return allocation
