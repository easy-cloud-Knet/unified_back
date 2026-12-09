"""beat 주기 작업을 DB의 Core마다 나눠 넣는다 (Core 목록이 런타임에 바뀌므로 beat 스케줄에 Core를 고정하지 않음)."""
from __future__ import annotations

from app.repositories.uow import UnitOfWorkFactory

MAINTENANCE_QUEUE = "maintenance"


class CoreFanout:
    def __init__(self, uow_factory: UnitOfWorkFactory, celery_app, expires: int = 60):
        self._uow, self._app, self._expires = uow_factory, celery_app, expires

    def core_ids(self) -> list[str]:
        with self._uow() as uow:
            return [h.id for h in uow.cores.not_removed()]

    def send(self, task_name: str) -> list[str]:
        ids = self.core_ids()
        for core_id in ids:
            self._app.send_task(task_name, args=[core_id], queue=MAINTENANCE_QUEUE, expires=self._expires)
        return ids
