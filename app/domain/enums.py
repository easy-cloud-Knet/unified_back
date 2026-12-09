from __future__ import annotations

from enum import Enum


class VmState(str, Enum):
    """DB에 저장하는 VM 수명주기 상태 (libvirt 런타임 상태와 별개)."""
    CREATING = "creating"
    RUNNING = "running"
    STOPPED = "stopped"
    DELETING = "deleting"
    DELETED = "deleted"
    FAILED = "failed"
    DISCONNECTED = "disconnected"     # Core 연결 끊김 (꺼짐 stopped 와 구분, 명령 불가)

    @property
    def is_busy(self) -> bool:
        return self in (VmState.CREATING, VmState.DELETING)


class CoreStatus(str, Enum):
    """core_hosts.status (07-core-lifecycle.md 1장)."""
    ACTIVE = "active"
    DISCONNECTED = "disconnected"
    DECOMMISSIONING = "decommissioning"
    REMOVED = "removed"


class JobOp(str, Enum):
    CREATE = "create"
    DELETE = "delete"
    START = "start"
    SHUTDOWN = "shutdown"
    SNAPSHOT = "snapshot"


class JobState(str, Enum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    COMPENSATING = "compensating"

    @property
    def is_terminal(self) -> bool:
        return self in (JobState.SUCCEEDED, JobState.FAILED)

    @property
    def is_active(self) -> bool:
        return not self.is_terminal


class PowerAction(str, Enum):
    RUN = "run"
    STOP = "stop"
    TERMINATE = "terminate"

    @property
    def job_op(self) -> JobOp:
        return {PowerAction.RUN: JobOp.START, PowerAction.STOP: JobOp.SHUTDOWN,
                PowerAction.TERMINATE: JobOp.DELETE}[self]


class ShareStatus(str, Enum):
    PENDING = "pending"
    ACCEPTED = "accepted"
    REJECTED = "rejected"


class AdminChangeStatus(str, Enum):
    PENDING = "pending"
    VERIFIED = "verified"
    REJECTED = "rejected"


class LibvirtState(int, Enum):
    """libvirt virDomainState (Core API 1.6)."""
    NOSTATE = 0
    RUNNING = 1
    BLOCKED = 2
    PAUSED = 3
    SHUTDOWN = 4
    SHUTOFF = 5
    CRASHED = 6
    PMSUSPENDED = 7


class HookStatus:
    """Redis `status` 문자열 (기존 Control/FE 호환)."""
    PREPARE_BEGIN = "prepare begin"
    START_BEGIN = "start begin"
    STARTED = "started begin"
    STOPPED = "stopped end"
    RELEASE = "release end"
    MIGRATE = "migrate begin"
    RESTORE = "restore begin"
    UNKNOWN = "unknown"

    KNOWN = frozenset({PREPARE_BEGIN, START_BEGIN, STARTED, STOPPED, RELEASE, MIGRATE, RESTORE, UNKNOWN,
                       "restort begin"})

    @classmethod
    def normalize(cls, status: str | None) -> str:
        if not status or status == "null":
            return cls.UNKNOWN
        if status == "restort begin":
            return cls.RESTORE
        return status if status in cls.KNOWN else cls.UNKNOWN

    @classmethod
    def from_libvirt(cls, state: int) -> str | None:
        """Core의 정수 상태를 hook 상태 문자열로 바꾼다. 대응이 없으면 None."""
        return {LibvirtState.RUNNING: cls.STARTED, LibvirtState.SHUTOFF: cls.STOPPED,
                LibvirtState.CRASHED: cls.STOPPED}.get(state)

    @classmethod
    def is_running(cls, status: str) -> bool:
        return status in (cls.STARTED, cls.START_BEGIN, cls.PREPARE_BEGIN)
