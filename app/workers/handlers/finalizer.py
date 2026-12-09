"""작업 상태 전이와 결과 이벤트 발행 (워커·reaper·콜백 처리가 공유)."""
from __future__ import annotations

from dataclasses import dataclass

from app.db.models_web import VmJob
from app.domain.enums import JobState, VmState
from app.infra.clock import Clock
from app.infra.events import EventPublisher
from app.infra.vm_state import VmListCache
from app.repositories.uow import UnitOfWork


@dataclass
class JobEvent:
    audience: list[str]
    data: dict


class JobFinalizer:
    def __init__(self, publisher: EventPublisher, list_cache: VmListCache, clock: Clock):
        self._publisher, self._cache, self._clock = publisher, list_cache, clock

    def transition(self, uow: UnitOfWork, job: VmJob, state: JobState, *, error: str | None = None,
                   vm_state: VmState | None = None, clear_current: bool = False) -> JobEvent:
        """uow 안에서 상태를 바꾸고 발행할 이벤트를 돌려준다 (발행은 commit 뒤 announce로)."""
        now = self._clock.now()
        job.state, job.updated_at = state.value, now
        if error is not None:
            job.error = error[:1000]
        vm = uow.vms.get(job.vm_uuid)
        if vm is not None:
            if vm_state is not None:
                vm.state = vm_state.value
                vm.error = error[:1000] if (vm_state is VmState.FAILED and error) else None
            if clear_current and vm.current_job_id == job.id:
                vm.current_job_id = None
        data = {"job_id": job.id, "vm_uuid": job.vm_uuid, "op": job.op, "state": job.state, "step": job.step,
                "error": job.error, "at": now.isoformat()}
        return JobEvent(uow.vms.audience(job.vm_uuid), data)

    def announce(self, event: JobEvent) -> None:
        self._cache.invalidate(event.audience)
        self._publisher.publish_many(event.audience, "vm.job", event.data)
