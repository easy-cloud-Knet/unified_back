"""Celery 앱 (broker: Redis db1, result backend 없음 — vm_jobs가 진실 원천)."""
from __future__ import annotations

from datetime import timedelta

from celery import Celery

from app.config import Settings

from app.workers.maintenance_fanout import MAINTENANCE_QUEUE


def build_celery(settings: Settings) -> Celery:
    app = Celery("doddle", broker=settings.celery_broker_url, include=["app.workers.tasks"])
    # Core 목록은 DB(core_hosts)가 원천이다. beat 는 fanout 작업만 넣고, fanout 이 Core마다 작업을 나눈다.
    def every(task: str, seconds: int) -> dict:
        return {"task": task, "schedule": timedelta(seconds=seconds),
                "options": {"queue": MAINTENANCE_QUEUE, "expires": 60}}

    schedule = {
        "fanout-core-sync": every("maint.fanout_core_sync", settings.core_sync_interval),  # → maint.sync_core
        "fanout-vm-sync": every("maint.fanout_vm_sync", settings.vm_sync_interval),       # → sync_vm_states
        "ensure-core-queues": every("maint.ensure_core_queues", 60),   # 공용 Core 워커의 큐 구독 보정
        "reap-jobs": every("maint.reap_jobs", 60),
    }
    app.conf.update(
        result_backend=None,
        task_ignore_result=True,
        task_acks_late=True,
        task_reject_on_worker_lost=True,
        worker_prefetch_multiplier=1,
        broker_transport_options={"visibility_timeout": 3600},
        broker_connection_retry_on_startup=True,
        task_default_queue="default",
        task_serializer="json",
        accept_content=["json"],
        timezone=settings.timezone,
        worker_send_task_events=True,
        beat_schedule=schedule,
    )
    return app


celery_app = build_celery(Settings())
