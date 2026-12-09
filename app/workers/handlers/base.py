"""워커 태스크 핸들러의 공통 흐름 (템플릿 메서드)."""
from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass, field

from app.clients.core import CoreGatewayFactory
from app.db.models_web import VmJob
from app.domain.enums import JobOp, JobState, VmState
from app.infra.clock import Clock
from app.infra.lock import DistributedLock
from app.infra.vm_state import VmStateStore
from app.repositories.uow import UnitOfWork, UnitOfWorkFactory
from app.services.allocator import ResourceAllocator, ResourceSpec
from app.workers.dispatcher import TASK_POLICIES
from app.workers.handlers.finalizer import JobFinalizer

log = logging.getLogger(__name__)


class RetryableJobError(Exception):
    """Celery 태스크가 self.retry 해야 함을 알린다."""

    def __init__(self, reason: str, countdown: int | None = None):
        super().__init__(reason)
        self.countdown = countdown


class TransientJobError(Exception):
    """재시도하면 성공할 수 있는 실패."""


class PermanentJobError(Exception):
    """재시도해도 같은 실패 (예: Core 400)."""


@dataclass
class WorkerDeps:
    """핸들러들이 공유하는 협력 객체 묶음 (parameter object)."""
    uow_factory: UnitOfWorkFactory
    core_factory: CoreGatewayFactory
    states: VmStateStore
    lock: DistributedLock
    allocator: ResourceAllocator
    finalizer: JobFinalizer
    clock: Clock


@dataclass
class JobContext:
    job_id: str
    vm_id: str
    op: JobOp
    core_id: str
    requested_by: str
    attempts: int
    step: str | None
    checkpoint: dict = field(default_factory=dict)

    @classmethod
    def of(cls, job: VmJob) -> "JobContext":
        return cls(job.id, job.vm_uuid, JobOp(job.op), job.core_id, job.requested_by, job.attempts, job.step,
                   dict(job.checkpoint or {}))


class JobRunner(ABC):
    LOCK_RETRY_COUNTDOWN = 5

    def __init__(self, deps: WorkerDeps):
        self.d = deps

    # ------------------------------------------------------------ 템플릿
    def handle(self, job_id: str, final_attempt: bool = True) -> bool:
        with self.d.uow_factory() as uow:
            job = uow.jobs.get(job_id)
            if job is None or JobState(job.state).is_terminal:
                log.info("job %s skipped (missing or finished)", job_id)
                return False
            ctx = JobContext.of(job)
        lock_key = f"lock:vm:{ctx.vm_id}"
        token = self.d.lock.acquire(lock_key, self.policy.lock_ttl)
        if token is None:
            raise RetryableJobError("vm locked", countdown=self.LOCK_RETRY_COUNTDOWN)
        try:
            self._mark_running(ctx)
            try:
                self.execute(ctx)
            except TransientJobError as e:
                if not final_attempt:
                    self._record_error(ctx, str(e))
                    raise RetryableJobError(str(e)) from e
                self._fail(ctx, str(e))
            except PermanentJobError as e:
                self._fail(ctx, str(e))
            else:
                if self._succeed(ctx):
                    self.after_success(ctx)
        finally:
            self.d.lock.release(lock_key, token)
        return True

    @property
    def policy(self):
        return TASK_POLICIES[self.policy_key]

    @property
    def policy_key(self) -> str:
        return self.op.value

    @property
    @abstractmethod
    def op(self) -> JobOp: ...

    @abstractmethod
    def execute(self, ctx: JobContext) -> None: ...

    # ------------------------------------------------------------ 하위 클래스 훅
    def compensate(self, ctx: JobContext, error: str) -> None:
        """실패 확정 전 외부 정리 (기본 없음)."""

    def on_success(self, uow: UnitOfWork, ctx: JobContext) -> VmState | None:
        return None

    def on_failure(self, uow: UnitOfWork, ctx: JobContext) -> VmState | None:
        return None

    def after_success(self, ctx: JobContext) -> None:
        """성공이 commit·발행된 뒤 (락 보유 중) 후속 처리."""

    # ------------------------------------------------------------ 공통 도우미
    def core(self, ctx: JobContext):
        return self.d.core_factory.for_core(ctx.core_id, read_timeout=self.policy.read_timeout)

    def save_checkpoint(self, ctx: JobContext, step: str | None = None) -> None:
        with self.d.uow_factory() as uow:
            job = uow.jobs.get(ctx.job_id)
            job.checkpoint = dict(ctx.checkpoint)
            if step is not None:
                job.step = ctx.step = step
            job.updated_at = self.d.clock.now()
            uow.commit()

    def spec_of(self, uow: UnitOfWork, vm_id: str) -> ResourceSpec | None:
        vm = uow.vms.get(vm_id)
        itype = uow.catalog.instance_type(vm.instance_type) if vm else None
        return ResourceSpec(itype.vcpu, itype.ram, itype.disk) if itype else None

    def release_reservation(self, uow: UnitOfWork, ctx: JobContext) -> None:
        if ctx.checkpoint.get("reservation_released"):
            return
        spec = self.spec_of(uow, ctx.vm_id)
        if spec is not None:
            self.d.allocator.release(uow, ctx.core_id, spec)
        ctx.checkpoint["reservation_released"] = True
        job = uow.jobs.get(ctx.job_id)
        job.checkpoint = dict(ctx.checkpoint)

    def _mark_running(self, ctx: JobContext) -> None:
        with self.d.uow_factory() as uow:
            job = uow.jobs.get(ctx.job_id)
            job.attempts += 1
            ctx.attempts = job.attempts
            event = self.d.finalizer.transition(uow, job, JobState.RUNNING)
            uow.commit()
        self.d.finalizer.announce(event)

    def _record_error(self, ctx: JobContext, error: str) -> None:
        with self.d.uow_factory() as uow:
            job = uow.jobs.get(ctx.job_id)
            job.error, job.updated_at = error[:1000], self.d.clock.now()
            uow.commit()

    def _succeed(self, ctx: JobContext) -> bool:
        with self.d.uow_factory() as uow:
            job = uow.jobs.get(ctx.job_id)
            if JobState(job.state).is_terminal:   # 콜백이 먼저 실패로 확정한 경우
                return False
            job.error = None
            vm_state = self.on_success(uow, ctx)
            event = self.d.finalizer.transition(uow, job, JobState.SUCCEEDED, vm_state=vm_state, clear_current=True)
            uow.commit()
        self.d.finalizer.announce(event)
        return True

    def _fail(self, ctx: JobContext, error: str) -> None:
        log.warning("job %s (%s %s) failed: %s", ctx.job_id, ctx.op.value, ctx.vm_id, error)
        with self.d.uow_factory() as uow:
            self.d.finalizer.transition(uow, uow.jobs.get(ctx.job_id), JobState.COMPENSATING)
            uow.commit()
        self.compensate(ctx, error)
        with self.d.uow_factory() as uow:
            job = uow.jobs.get(ctx.job_id)
            job.checkpoint = dict(ctx.checkpoint)
            vm_state = self.on_failure(uow, ctx)
            event = self.d.finalizer.transition(uow, job, JobState.FAILED, error=error, vm_state=vm_state,
                                                clear_current=True)
            uow.commit()
        self.d.finalizer.announce(event)
