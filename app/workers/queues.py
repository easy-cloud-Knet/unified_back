"""Core 큐 구독 관리. Core가 런타임에 연결·삭제되므로 워커가 구독할 `core.<id>` 큐도 바뀐다."""
from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from typing import Iterable

from app.workers.dispatcher import core_queue

log = logging.getLogger(__name__)

CORE_WORKER_PREFIX = "cores@"     # entrypoint.sh worker-cores 의 노드 이름 접두사


class CoreQueueRegistry(ABC):
    @abstractmethod
    def ensure(self, core_ids: Iterable[str]) -> None:
        """공용 Core 워커들이 이 Core 큐들을 소비하게 한다 (이미 소비 중이면 아무 일 없음)."""

    @abstractmethod
    def drop(self, core_id: str) -> None:
        """삭제된 Core의 큐 소비를 멈춘다."""


class CeleryCoreQueueRegistry(CoreQueueRegistry):
    """Celery remote control 로 `cores@*` 워커에 add_consumer / cancel_consumer 를 보낸다.

    브로커 장애로 실패해도 예외를 올리지 않는다: beat 의 maint.ensure_core_queues 가 60초마다 다시 맞춘다.
    """

    def __init__(self, celery_app, ping_timeout: float = 1.0):
        self._app, self._timeout = celery_app, ping_timeout

    def _workers(self) -> list[str]:
        replies = self._app.control.ping(timeout=self._timeout) or []
        names = [name for reply in replies for name in reply]
        return [n for n in names if n.startswith(CORE_WORKER_PREFIX)]

    def ensure(self, core_ids: Iterable[str]) -> None:
        ids = list(core_ids)
        try:
            workers = self._workers()
            if not workers:
                return
            for core_id in ids:
                self._app.control.add_consumer(core_queue(core_id), destination=workers, reply=False)
        except Exception as e:  # noqa: BLE001
            log.warning("ensure core queues %s failed: %s", ids, e)

    def drop(self, core_id: str) -> None:
        try:
            workers = self._workers()
            if workers:
                self._app.control.cancel_consumer(core_queue(core_id), destination=workers, reply=False)
        except Exception as e:  # noqa: BLE001
            log.warning("drop core queue %s failed: %s", core_id, e)
