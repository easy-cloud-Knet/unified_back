"""Celery 앱 (broker: Redis db1, result backend 없음 — vm_jobs가 진실 원천)."""
from __future__ import annotations

from datetime import timedelta

from celery import Celery

from app.config import Settings

MAINTENANCE_QUEUE = "maintenance"


def build_celery(settings: Settings) -> Celery:
    app = Celery("doddle", broker=settings.celery_broker_url, include=["app.workers.tasks"])
    schedule: dict = {}
    for core_id in settings.core_endpoints:
        schedule[f"sync-core-{core_id}"] = {
            "task": "maint.sync_core", "schedule": timedelta(seconds=30), "args": [core_id],
            "options": {"queue": MAINTENANCE_QUEUE, "expires": 60}}
        schedule[f"sync-vm-states-{core_id}"] = {
            "task": "maint.sync_vm_states", "schedule": timedelta(seconds=60), "args": [core_id],
            "options": {"queue": MAINTENANCE_QUEUE, "expires": 60}}
    schedule["reap-jobs"] = {"task": "maint.reap_jobs", "schedule": timedelta(seconds=60),
                             "options": {"queue": MAINTENANCE_QUEUE, "expires": 60}}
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
