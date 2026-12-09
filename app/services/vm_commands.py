"""VM 명령 접수 (master 역할): 검증·권한·예약·작업 생성 후 Celery로 디스패치하고 202를 돌려준다."""
from __future__ import annotations

import logging
from dataclasses import dataclass

from app.db.models_web import VirtualMachine, VmJob
from app.domain.enums import CoreStatus, JobOp, JobState, PowerAction, VmState
from app.domain.errors import ConflictError, InvalidRequestError, JobInProgressError
from app.infra.clock import Clock
from app.infra.ids import IdFactory
from app.infra.vm_state import VmListCache
from app.repositories.uow import UnitOfWork, UnitOfWorkFactory
from app.services.access import VmAccessPolicy
from app.services.allocator import ResourceAllocator, ResourceSpec
from app.workers.dispatcher import JobDispatcher

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class CreateVmCommand:
    name: str
    os_id: int
    type_id: int


@dataclass(frozen=True)
class JobTicket:
    job_id: str
    vm_id: str
    op: JobOp
    vm_state: VmState


class VmCommandService:
    def __init__(self, uow_factory: UnitOfWorkFactory, allocator: ResourceAllocator, dispatcher: JobDispatcher,
                 ids: IdFactory, clock: Clock, list_cache: VmListCache, policy: VmAccessPolicy | None = None):
        self._uow, self._allocator, self._dispatcher = uow_factory, allocator, dispatcher
        self._ids, self._clock, self._cache = ids, clock, list_cache
        self._policy = policy or VmAccessPolicy()

    # ------------------------------------------------------------ 생성
    def request_create(self, user_id: str, cmd: CreateVmCommand) -> JobTicket:
        name = cmd.name.strip()
        if not name or len(name) > 100:
            raise InvalidRequestError("Invalid VM name")
        with self._uow() as uow:
            itype = uow.catalog.instance_type(cmd.type_id)
            if itype is None:
                raise InvalidRequestError(f"Invalid instance type: {cmd.type_id}")
            if uow.catalog.os_image(cmd.os_id) is None:
                raise InvalidRequestError(f"Invalid OS: {cmd.os_id}")
            host = self._allocator.reserve(uow, ResourceSpec(itype.vcpu, itype.ram, itype.disk))
            vm_id = self._ids.new_vm_id()
            now = self._clock.now()
            job = self._new_job(vm_id, JobOp.CREATE, host.id, user_id)
            uow.vms.add(VirtualMachine(vm_id=vm_id, owner_id=user_id, vm_name=name, is_public=False,
                                       instance_type=cmd.type_id, os=cmd.os_id, created_at=now,
                                       state=VmState.CREATING.value, current_job_id=job.id, core_id=host.id))
            uow.web.flush()
            uow.jobs.add(job)
            uow.commit()
        self._cache.invalidate([user_id])
        self._dispatch(job)
        return JobTicket(job.id, vm_id, JobOp.CREATE, VmState.CREATING)

    # ------------------------------------------------------------ 시작·정지·삭제
    def request_power(self, user_id: str, vm_id: str, action: PowerAction) -> JobTicket:
        if action is PowerAction.TERMINATE:
            return self.request_delete(user_id, vm_id)
        with self._uow() as uow:
            vm = self._policy.load(uow, vm_id, for_update=True)
            self._policy.require_member(uow, vm, user_id, "You are not allowed to control this VM")
            self._require_core_usable(uow, vm)
            job = self._start_job(uow, vm, action.job_op, user_id)
            state = VmState(vm.state)
        self._dispatch(job)
        return JobTicket(job.id, vm_id, action.job_op, state)

    def request_delete(self, user_id: str, vm_id: str, *, as_admin: bool = False) -> JobTicket:
        """as_admin: Core 삭제 결정(관리자)으로 지우는 경우. owner·Core 상태 검사를 건너뛴다."""
        with self._uow() as uow:
            vm = self._policy.load(uow, vm_id, for_update=True)
            if not as_admin:
                self._policy.require_owner(vm, user_id, "Only the VM owner can delete it")
                self._require_core_usable(uow, vm)
            job = self._start_job(uow, vm, JobOp.DELETE, user_id, new_state=VmState.DELETING)
            audience = uow.vms.audience(vm_id)
        self._cache.invalidate(audience)
        self._dispatch(job)
        return JobTicket(job.id, vm_id, JobOp.DELETE, VmState.DELETING)

    def rename(self, user_id: str, vm_id: str, new_name: str) -> str:
        with self._uow() as uow:
            vm = self._policy.load(uow, vm_id)
            self._policy.require_owner(vm, user_id, "Only the VM owner can rename it")
            vm.vm_name = new_name
            audience = uow.vms.audience(vm_id)
            uow.commit()
        self._cache.invalidate(audience)
        return new_name

    # ------------------------------------------------------------ 내부
    @staticmethod
    def _require_core_usable(uow: UnitOfWork, vm: VirtualMachine) -> None:
        """Core가 끊겼거나 삭제 중이면 명령을 받지 않는다 (07-core-lifecycle.md 1장 표)."""
        host = uow.cores.get(vm.core_id) if vm.core_id else None
        if vm.state == VmState.DISCONNECTED.value or (host and host.status == CoreStatus.DISCONNECTED.value):
            raise ConflictError("core disconnected")
        if host and host.status == CoreStatus.DECOMMISSIONING.value:
            raise ConflictError("core is being removed")

    def _start_job(self, uow: UnitOfWork, vm: VirtualMachine, op: JobOp, user_id: str,
                   new_state: VmState | None = None) -> VmJob:
        if VmState(vm.state).is_busy or uow.jobs.active_for_vm(vm.vm_id) is not None:
            raise JobInProgressError()
        if not vm.core_id:
            raise ConflictError("VM has no core assigned")
        job = self._new_job(vm.vm_id, op, vm.core_id, user_id)
        uow.jobs.add(job)
        vm.current_job_id = job.id
        if new_state is not None:
            vm.state = new_state.value
        uow.commit()
        return job

    def _new_job(self, vm_id: str, op: JobOp, core_id: str, user_id: str) -> VmJob:
        now = self._clock.now()
        return VmJob(id=self._ids.new_job_id(), vm_uuid=vm_id, op=op.value, state=JobState.QUEUED.value,
                     core_id=core_id, attempts=0, enqueue_count=1, requested_by=user_id, checkpoint={},
                     created_at=now, updated_at=now)

    def _dispatch(self, job: VmJob) -> None:
        try:
            self._dispatcher.dispatch(job.id, job.op, job.core_id)
        except Exception as e:  # noqa: BLE001 - 브로커 장애여도 작업은 DB에 있고 reaper가 처리
            log.error("dispatch failed for job %s: %s", job.id, e)
