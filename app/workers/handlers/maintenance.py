"""beat 주기 작업: Core 자원 동기화, VM 상태 보정, 멈춘 작업 정리."""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import timedelta

from app.clients.core import CoreError, CoreGatewayFactory
from app.domain.enums import HookStatus, JobOp, JobState, LibvirtState, VmState
from app.infra.clock import Clock
from app.infra.vm_state import VmStateStore
from app.repositories.uow import UnitOfWorkFactory
from app.services.allocator import ResourceAllocator, ResourceSpec
from app.workers.dispatcher import JobDispatcher
from app.workers.handlers.finalizer import JobFinalizer

log = logging.getLogger(__name__)


@dataclass
class SyncReport:
    corrected: list[str] = field(default_factory=list)
    missing_on_core: list[str] = field(default_factory=list)
    unknown_on_core: list[str] = field(default_factory=list)


class CoreSyncService:
    DEAD_AFTER_FAILURES = 3

    def __init__(self, uow_factory: UnitOfWorkFactory, core_factory: CoreGatewayFactory, states: VmStateStore,
                 clock: Clock):
        self._uow, self._cores, self._states, self._clock = uow_factory, core_factory, states, clock

    def sync_core(self, core_id: str) -> bool:
        core = self._cores.for_core(core_id, read_timeout=5)
        try:
            cpu, mem, disk = (core.status_host(t) for t in (0, 1, 2))
            totals = (int(cpu["vcpu_status"]["total"]), int(mem["total_gb"]), int(disk["total_gb"]))
        except (CoreError, KeyError, TypeError, ValueError) as e:
            with self._uow() as uow:
                host = uow.cores.get_for_update(core_id)
                if host is not None:
                    host.fail_count += 1
                    if host.fail_count >= self.DEAD_AFTER_FAILURES:
                        host.is_alive = False
                    uow.commit()
            log.warning("sync_core %s failed: %s", core_id, e)
            return False
        with self._uow() as uow:
            host = uow.cores.get_for_update(core_id)
            if host is None:
                return False
            host.total_vcpu, host.total_mem_gib, host.total_disk_gib = totals
            host.is_alive, host.fail_count, host.last_seen_at = True, 0, self._clock.now()
            uow.commit()
        return True

    def sync_vm_states(self, core_id: str) -> SyncReport:
        report = SyncReport()
        try:
            actual = self._cores.for_core(core_id, read_timeout=10).all_uuid_status_list()
        except CoreError as e:
            log.warning("sync_vm_states %s failed: %s", core_id, e)
            return report
        now_ts = self._clock.timestamp()
        with self._uow() as uow:
            vms = uow.vms.on_core(core_id)
            known = {vm.vm_id for vm in vms}
            for vm in sorted(vms, key=lambda v: v.vm_id):
                if VmState(vm.state).is_busy:
                    continue
                if vm.vm_id not in actual:
                    report.missing_on_core.append(vm.vm_id)
                    continue
                libvirt_state = actual[vm.vm_id]
                desired = HookStatus.from_libvirt(libvirt_state)
                current = self._states.get(vm.vm_id)
                if desired and (current is None or HookStatus.is_running(current.status) != (
                        desired == HookStatus.STARTED)):
                    self._states.apply_status(vm.vm_id, desired, now_ts)
                    report.corrected.append(vm.vm_id)
                if vm.state in (VmState.RUNNING.value, VmState.STOPPED.value):
                    vm.state = (VmState.RUNNING if libvirt_state == LibvirtState.RUNNING else VmState.STOPPED).value
            uow.commit()
        report.unknown_on_core = sorted(set(actual) - known)
        if report.missing_on_core or report.unknown_on_core:
            log.warning("core %s drift: missing=%s unknown=%s", core_id, report.missing_on_core,
                        report.unknown_on_core)
        return report


class JobReaper:
    """브로커 장애 등으로 `queued`에 남은 작업을 한 번 다시 넣고, 그래도 남으면 실패 처리한다."""

    QUEUED_TIMEOUT = timedelta(minutes=1)
    MAX_ENQUEUE = 2

    def __init__(self, uow_factory: UnitOfWorkFactory, dispatcher: JobDispatcher, allocator: ResourceAllocator,
                 finalizer: JobFinalizer, clock: Clock):
        self._uow, self._dispatcher, self._allocator = uow_factory, dispatcher, allocator
        self._finalizer, self._clock = finalizer, clock

    def reap(self) -> None:
        now = self._clock.now()
        with self._uow() as uow:
            stale = [j.id for j in uow.jobs.queued_before(now - self.QUEUED_TIMEOUT)]
        for job_id in stale:
            self._handle(job_id)

    def _handle(self, job_id: str) -> None:
        with self._uow() as uow:
            job = uow.jobs.get_for_update(job_id)
            if job is None or job.state != JobState.QUEUED.value:
                return
            if job.enqueue_count < self.MAX_ENQUEUE:
                try:
                    self._dispatcher.dispatch(job.id, job.op, job.core_id)
                except Exception as e:  # noqa: BLE001
                    log.error("reaper re-dispatch failed for %s: %s", job.id, e)
                job.enqueue_count += 1
                job.updated_at = self._clock.now()
                uow.commit()
                return
            op = JobOp(job.op)
            vm_state = None
            if op is JobOp.CREATE:
                vm = uow.vms.get(job.vm_uuid)
                itype = uow.catalog.instance_type(vm.instance_type) if vm else None
                if itype is not None:
                    self._allocator.release(uow, job.core_id, ResourceSpec(itype.vcpu, itype.ram, itype.disk))
                    job.checkpoint = {**(job.checkpoint or {}), "reservation_released": True, "compensated": True}
                vm_state = VmState.FAILED
            elif op is JobOp.DELETE:
                vm_state = VmState.FAILED
            event = self._finalizer.transition(uow, job, JobState.FAILED, error="enqueue timeout", vm_state=vm_state,
                                               clear_current=True)
            uow.commit()
        self._finalizer.announce(event)
