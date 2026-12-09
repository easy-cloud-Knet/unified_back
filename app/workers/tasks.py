"""Celery 태스크 (얇은 어댑터). 로직은 handlers/의 클래스에 있다."""
from __future__ import annotations

import random

from celery.signals import worker_ready

from app.infra.lock import LockNotAcquired
from app.workers.celery_app import celery_app
from app.workers.dispatcher import TASK_POLICIES, core_queue
from app.workers.maintenance_fanout import CoreFanout
from app.workers.queues import CORE_WORKER_PREFIX
from app.workers.handlers.base import RetryableJobError
from app.workers.runtime import worker_container

BACKOFF_BASE, BACKOFF_MAX = 2, 60


def backoff(retries: int) -> int:
    return min(BACKOFF_MAX, BACKOFF_BASE * (2 ** retries)) + random.randint(0, 2)


def _run_job(task, handler_name: str, job_id: str) -> None:
    policy = TASK_POLICIES[task.policy_key]
    handler = getattr(worker_container(), handler_name)
    final = task.request.retries >= policy.max_retries
    try:
        handler.handle(job_id, final_attempt=final)
    except RetryableJobError as e:
        countdown = e.countdown if e.countdown is not None else backoff(task.request.retries)
        # 락 대기 재시도까지 감안해 여유를 둔다. 실패 확정은 final_attempt로 핸들러가 한다.
        raise task.retry(exc=e, countdown=countdown, max_retries=policy.max_retries + 10)


def _job_task(name: str, policy_key: str, handler_name: str):
    policy = TASK_POLICIES[policy_key]

    @celery_app.task(bind=True, name=name, soft_time_limit=policy.soft_time_limit, time_limit=policy.time_limit,
                     acks_late=True)
    def task(self, job_id: str) -> None:
        _run_job(self, handler_name, job_id)

    task.policy_key = policy_key
    return task


vm_create = _job_task("vm.create", "create", "create_saga")
vm_delete = _job_task("vm.delete", "delete", "delete_handler")
vm_start = _job_task("vm.start", "start", "power_handler")
vm_shutdown = _job_task("vm.shutdown", "shutdown", "power_handler")
vm_compensate_create = _job_task("vm.compensate_create", "compensate_create", "create_compensator")


def _exclusive(container, key: str, ttl: int, fn) -> None:
    """beat 작업이 겹치면 건너뛴다 (다음 주기에 다시 실행)."""
    try:
        with container.lock.hold(key, ttl):
            fn()
    except LockNotAcquired:
        pass


@celery_app.task(name="maint.sync_core", soft_time_limit=30, time_limit=45)
def sync_core(core_id: str) -> None:
    c = worker_container()
    _exclusive(c, f"lock:beat:sync_core:{core_id}", 45, lambda: c.core_sync.sync_core(core_id))


@celery_app.task(name="maint.sync_vm_states", soft_time_limit=30, time_limit=45)
def sync_vm_states(core_id: str) -> None:
    c = worker_container()
    _exclusive(c, f"lock:beat:sync_vm_states:{core_id}", 45, lambda: c.core_sync.sync_vm_states(core_id))


@celery_app.task(name="maint.reap_jobs", soft_time_limit=60, time_limit=90)
def reap_jobs() -> None:
    c = worker_container()
    _exclusive(c, "lock:beat:reap_jobs", 90, c.reaper.reap)


@celery_app.task(name="maint.fanout_core_sync", soft_time_limit=20, time_limit=30)
def fanout_core_sync() -> None:
    CoreFanout(worker_container().uow_factory, celery_app).send("maint.sync_core")


@celery_app.task(name="maint.fanout_vm_sync", soft_time_limit=20, time_limit=30)
def fanout_vm_sync() -> None:
    CoreFanout(worker_container().uow_factory, celery_app).send("maint.sync_vm_states")


@celery_app.task(name="maint.ensure_core_queues", soft_time_limit=20, time_limit=30)
def ensure_core_queues() -> None:
    c = worker_container()
    c.queue_registry.ensure(CoreFanout(c.uow_factory, celery_app).core_ids())


@worker_ready.connect
def subscribe_core_queues(sender=None, **_) -> None:
    """공용 Core 워커(`cores@...`)는 시작할 때 DB의 Core 큐를 모두 구독한다."""
    hostname = getattr(sender, "hostname", "") or ""
    if not hostname.startswith(CORE_WORKER_PREFIX):
        return
    for core_id in CoreFanout(worker_container().uow_factory, celery_app).core_ids():
        sender.add_task_queue(core_queue(core_id))
