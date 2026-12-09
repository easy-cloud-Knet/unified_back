"""VM 삭제 핸들러: Core 삭제가 확정된 뒤에만 CMS·core_base·Guacamole·Redis 정리와 자원 반환을 한다."""
from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from app.clients.cms import CmsGateway
from app.clients.core import CoreBadRequestError, CoreHttpError, CoreNotFoundError, CoreUnavailableError
from app.clients.guacamole import GuacamoleProvisioner
from app.domain.enums import JobOp, VmState
from app.repositories.uow import UnitOfWork
from app.workers.handlers.base import JobContext, JobRunner, PermanentJobError, TransientJobError, WorkerDeps

if TYPE_CHECKING:
    from app.services.core_lifecycle import CoreLifecycleService

log = logging.getLogger(__name__)


class VmDeleteHandler(JobRunner):
    def __init__(self, deps: WorkerDeps, cms: CmsGateway, guac: GuacamoleProvisioner,
                 lifecycle: "CoreLifecycleService | None" = None):
        super().__init__(deps)
        self.cms, self.guac, self.lifecycle = cms, guac, lifecycle

    @property
    def op(self) -> JobOp:
        return JobOp.DELETE

    def execute(self, ctx: JobContext) -> None:
        try:
            self.core(ctx).delete_vm(ctx.vm_id, 0)
        except CoreNotFoundError:
            log.info("deleteVM: %s already gone", ctx.vm_id)
        except CoreBadRequestError as e:
            raise PermanentJobError(f"Core rejected deleteVM: {e.describe()}") from e
        except CoreUnavailableError as e:
            if not self._core_being_removed(ctx):
                raise TransientJobError(f"Core unavailable: {e}") from e
            log.warning("deleteVM %s: core %s unreachable while decommissioning, purging backend records only",
                        ctx.vm_id, ctx.core_id)
        except CoreHttpError as e:
            raise TransientJobError(f"Core deleteVM failed: {e.describe()}") from e
        self._cleanup(ctx)

    def _core_being_removed(self, ctx: JobContext) -> bool:
        return self.lifecycle is not None and self.lifecycle.is_decommissioning(ctx.core_id)

    def after_success(self, ctx: JobContext) -> None:
        if self.lifecycle is not None:
            self.lifecycle.finish_if_empty(ctx.core_id)

    def _cleanup(self, ctx: JobContext) -> None:
        """Core 이후 단계는 실패해도 삭제 자체는 성공으로 본다 (로그만)."""
        with self.d.uow_factory() as uow:
            info = uow.instances.get(ctx.vm_id)
            ip = info.inst_ip if info else None
        for name, action in (
            ("cms", lambda: ip and self.cms.release(ip)),
            ("core_base", lambda: self._remove_instance(ctx.vm_id)),
            ("guacamole", lambda: self.guac.cleanup(ctx.vm_id)),
            ("redis", lambda: self.d.states.delete(ctx.vm_id)),
        ):
            try:
                action()
            except Exception as e:  # noqa: BLE001
                log.error("delete cleanup %s failed for %s: %s", name, ctx.vm_id, e)

    def _remove_instance(self, vm_id: str) -> None:
        with self.d.uow_factory() as uow:
            uow.instances.remove(vm_id)
            uow.commit()

    def on_success(self, uow: UnitOfWork, ctx: JobContext) -> VmState | None:
        create_job = uow.jobs.latest_for(ctx.vm_id, JobOp.CREATE)
        if not (create_job and (create_job.checkpoint or {}).get("reservation_released")):
            self.release_reservation(uow, ctx)   # 생성 실패로 이미 반환된 예약은 두 번 반환하지 않는다
        return VmState.DELETED

    def on_failure(self, uow: UnitOfWork, ctx: JobContext) -> VmState | None:
        return VmState.FAILED
