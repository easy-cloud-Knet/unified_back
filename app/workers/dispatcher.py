"""작업 디스패치 (master → broker). 큐 이름·만료·재시도 정책을 한 곳에서 관리한다."""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass


@dataclass(frozen=True)
class TaskPolicy:
    task_name: str
    expires: int            # 초. 큐에 이만큼 있으면 실행하지 않음
    max_retries: int
    soft_time_limit: int
    time_limit: int
    read_timeout: float     # Core HTTP read timeout

    @property
    def lock_ttl(self) -> int:
        return self.time_limit


TASK_POLICIES: dict[str, TaskPolicy] = {
    "create": TaskPolicy("vm.create", expires=600, max_retries=5, soft_time_limit=600, time_limit=660,
                         read_timeout=180),
    "delete": TaskPolicy("vm.delete", expires=1800, max_retries=5, soft_time_limit=300, time_limit=330,
                         read_timeout=60),
    "start": TaskPolicy("vm.start", expires=120, max_retries=3, soft_time_limit=60, time_limit=90, read_timeout=30),
    "shutdown": TaskPolicy("vm.shutdown", expires=120, max_retries=3, soft_time_limit=60, time_limit=90,
                           read_timeout=30),
    "compensate_create": TaskPolicy("vm.compensate_create", expires=3600, max_retries=5, soft_time_limit=300,
                                    time_limit=330, read_timeout=60),
}


def core_queue(core_id: str) -> str:
    return f"core.{core_id}"


class JobDispatcher(ABC):
    @abstractmethod
    def dispatch(self, job_id: str, op: str, core_id: str) -> None: ...


class CeleryJobDispatcher(JobDispatcher):
    def __init__(self, celery_app):
        self._app = celery_app

    def dispatch(self, job_id: str, op: str, core_id: str) -> None:
        policy = TASK_POLICIES[op]
        self._app.send_task(policy.task_name, args=[job_id], queue=core_queue(core_id), task_id=job_id,
                            expires=policy.expires)
