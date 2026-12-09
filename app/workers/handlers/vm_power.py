"""VM 시작·정지 핸들러."""
from __future__ import annotations

from app.clients.core import (
    CoreBadRequestError,
    CoreError,
    CoreHttpError,
    CoreNotFoundError,
    CoreUnavailableError,
)
from app.domain.enums import HookStatus, JobOp, LibvirtState, VmState
from app.repositories.uow import UnitOfWork
from app.workers.handlers.base import JobContext, JobRunner, PermanentJobError, TransientJobError


class VmPowerHandler(JobRunner):
    """op(start/shutdown)는 작업 행에서 읽는다. 이미 원하는 상태면 성공으로 본다 (멱등)."""

    TARGET = {JobOp.START: LibvirtState.RUNNING, JobOp.SHUTDOWN: LibvirtState.SHUTOFF}

    @property
    def op(self) -> JobOp:
        return JobOp.START

    @property
    def policy_key(self) -> str:
        return "start"

    def execute(self, ctx: JobContext) -> None:
        core = self.core(ctx)
        action = core.boot_vm if ctx.op is JobOp.START else core.force_shutdown_vm
        try:
            action(ctx.vm_id)
        except CoreNotFoundError as e:
            raise PermanentJobError(f"domain not found on core: {e.describe()}") from e
        except CoreBadRequestError as e:
            raise PermanentJobError(f"Core rejected request: {e.describe()}") from e
        except CoreUnavailableError as e:
            raise TransientJobError(f"Core unavailable: {e}") from e
        except CoreHttpError as e:
            if self._current_state(core, ctx) == self.TARGET[ctx.op]:
                return
            raise TransientJobError(f"Core {ctx.op.value} failed: {e.describe()}") from e

    @staticmethod
    def _current_state(core, ctx: JobContext) -> int | None:
        try:
            return core.current_state(ctx.vm_id)
        except CoreError as e:
            raise TransientJobError(f"Core status check failed: {e}") from e

    def on_success(self, uow: UnitOfWork, ctx: JobContext) -> VmState | None:
        if ctx.op is JobOp.SHUTDOWN:
            self.d.states.apply_status(ctx.vm_id, HookStatus.STOPPED, self.d.clock.timestamp())
            return VmState.STOPPED
        return VmState.RUNNING
