"""Core → 백엔드 통보 처리: libvirt hook 이벤트와 NEW Core 콜백(POST /vm/redis)."""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from app.domain.enums import HookStatus, JobOp, JobState, VmState
from app.domain.errors import InvalidRequestError, NotFoundError
from app.infra.clock import Clock
from app.infra.events import EventPublisher
from app.infra.vm_state import VmStateStore
from app.repositories.uow import UnitOfWorkFactory
from app.workers.dispatcher import JobDispatcher
from app.workers.handlers.finalizer import JobFinalizer

log = logging.getLogger(__name__)

HOOK_EVENTS = frozenset({"prepare", "start", "started", "stopped", "release", "migrate", "restore", "reconnect",
                         "attach"})
OPERATION_ALIASES = {
    "createvm": JobOp.CREATE,
    "bootvm": JobOp.START,
    "forceshutdownvm": JobOp.SHUTDOWN, "forceshutdownuuid": JobOp.SHUTDOWN,
    "deletevm": JobOp.DELETE,
}


@dataclass(frozen=True)
class HookEvent:
    uuid: str
    event: str
    sub: str
    ts: int
    core_id: str | None = None

    @property
    def status(self) -> str:
        raw = f"{self.event} {self.sub}".strip()
        return HookStatus.RESTORE if self.event == "restore" else raw


@dataclass(frozen=True)
class OperationFailure:
    uuid: str
    op: JobOp
    code: int | None
    error_type: str
    message: str

    def describe(self) -> str:
        return " ".join(p for p in (str(self.code or ""), self.error_type, f"({self.message})" if self.message else "")
                        if p).strip()


class CallbackParser:
    """대소문자·구분자가 다른 키(`UUID`/`uuid`, `error type`/`errorType`)를 같은 값으로 읽는다."""

    @staticmethod
    def _norm(payload: dict) -> dict[str, Any]:
        return {str(k).lower().replace(" ", "").replace("_", "").replace("-", ""): v for k, v in payload.items()}

    @classmethod
    def parse(cls, payload: Any) -> HookEvent | OperationFailure | tuple[str, str]:
        if not isinstance(payload, dict):
            raise InvalidRequestError("Invalid request body")
        p = cls._norm(payload)
        uuid = p.get("uuid")
        if not uuid:
            raise InvalidRequestError("uuid is required")
        operation = p.get("operation") or p.get("op")
        if operation:
            op = OPERATION_ALIASES.get(str(operation).lower())
            if op is None:
                raise InvalidRequestError(f"unknown operation: {operation}")
            raw_code = p.get("code")
            code = int(raw_code) if raw_code is not None and str(raw_code).isdigit() else None
            return OperationFailure(str(uuid), op, code, str(p.get("errortype") or ""),
                                    str(p.get("message") or p.get("errordebug") or ""))
        if "status" in p:
            return str(uuid), HookStatus.normalize(p.get("status"))
        raise InvalidRequestError("unknown callback payload")


class CoreEventService:
    # 작업 실패 통보를 받은 뒤 VM이 있어야 할 상태 (시작 실패 → 꺼져 있음, 정지 실패 → 켜져 있음)
    STATE_AFTER_FAILURE = {JobOp.CREATE: VmState.FAILED, JobOp.DELETE: VmState.FAILED,
                           JobOp.START: VmState.STOPPED, JobOp.SHUTDOWN: VmState.RUNNING}

    def __init__(self, uow_factory: UnitOfWorkFactory, states: VmStateStore, publisher: EventPublisher,
                 dispatcher: JobDispatcher, finalizer: JobFinalizer, clock: Clock):
        self._uow, self._states, self._publisher = uow_factory, states, publisher
        self._dispatcher, self._finalizer, self._clock = dispatcher, finalizer, clock

    # ------------------------------------------------------------ hook (새 형식)
    def handle_hook(self, event: HookEvent) -> bool:
        if event.event not in HOOK_EVENTS:
            raise InvalidRequestError(f"unknown hook event: {event.event}")
        return self._apply_status(event.uuid, event.status, event.ts)

    # ------------------------------------------------------------ NEW Core 콜백
    def handle_callback(self, payload: Any) -> str:
        parsed = CallbackParser.parse(payload)
        if isinstance(parsed, OperationFailure):
            return self._handle_failure(parsed)
        uuid, status = parsed
        return "status_updated" if self._apply_status(uuid, status, self._clock.timestamp()) else "ignored"

    def _apply_status(self, uuid: str, status: str, ts: int) -> bool:
        if not self._states.apply_status(uuid, status, ts):
            return False
        with self._uow() as uow:
            audience = uow.vms.audience(uuid)
        self._publisher.publish_many(audience, "vm.status", {"vm_uuid": uuid, "status": status, "ts": ts})
        return True

    def _handle_failure(self, failure: OperationFailure) -> str:
        with self._uow() as uow:
            vm = uow.vms.get(failure.uuid)
            if vm is None:
                raise NotFoundError("VM not found")
            job = uow.jobs.latest_for(failure.uuid, failure.op)
            if job is None or job.state == JobState.FAILED.value:
                return "ignored"
            vm_state = self.STATE_AFTER_FAILURE[failure.op]
            event = self._finalizer.transition(uow, job, JobState.FAILED, error=f"Core: {failure.describe()}",
                                               vm_state=vm_state, clear_current=True)
            job_id, core_id = job.id, job.core_id
            uow.commit()
        self._finalizer.announce(event)
        if failure.op is JobOp.CREATE:
            try:
                self._dispatcher.dispatch(job_id, "compensate_create", core_id)
            except Exception as e:  # noqa: BLE001
                log.error("failed to dispatch compensation for %s: %s", job_id, e)
        return "job_failed"
