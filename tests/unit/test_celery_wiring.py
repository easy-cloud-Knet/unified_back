"""2.13 Celery 배선 (R-01 ~ R-03)"""
from datetime import timedelta

from app.workers.celery_app import build_celery
from app.workers.dispatcher import CeleryJobDispatcher, TASK_POLICIES
from tests.conftest import make_settings


class FakeCelery:
    def __init__(self):
        self.sent = []

    def send_task(self, name, args=None, kwargs=None, **options):
        self.sent.append((name, args, options))


def test_dispatcher_routes_to_core_queue():
    """R-01"""
    app = FakeCelery()
    d = CeleryJobDispatcher(app)
    d.dispatch("01JOB", "create", "core2")
    name, args, opts = app.sent[0]
    assert name == "vm.create" and args == ["01JOB"]
    assert opts["queue"] == "core.core2" and opts["task_id"] == "01JOB"
    assert opts["expires"] == 600
    d.dispatch("01JOB2", "start", "core1")
    assert app.sent[1][0] == "vm.start" and app.sent[1][2]["expires"] == 120
    assert TASK_POLICIES["delete"].expires == 1800


def test_beat_schedule_per_core():
    """R-02"""
    app = build_celery(make_settings())
    sched = app.conf.beat_schedule
    assert sched["sync-core-core1"]["schedule"] == timedelta(seconds=30)
    assert sched["sync-core-core1"]["args"] == ["core1"]
    assert sched["sync-core-core1"]["options"]["queue"] == "maintenance"
    assert sched["sync-vm-states-core2"]["schedule"] == timedelta(seconds=60)
    assert sched["reap-jobs"]["task"] == "maint.reap_jobs"


def test_reliability_settings():
    """R-03"""
    conf = build_celery(make_settings()).conf
    assert conf.task_acks_late and conf.task_reject_on_worker_lost
    assert conf.worker_prefetch_multiplier == 1
    assert conf.broker_transport_options["visibility_timeout"] == 3600
    assert conf.task_ignore_result
    assert conf.result_backend is None


def test_tasks_registered():
    app = build_celery(make_settings())
    import app.workers.tasks  # noqa: F401  태스크 등록
    from app.workers.celery_app import celery_app
    names = set(celery_app.tasks.keys())
    assert {"vm.create", "vm.start", "vm.shutdown", "vm.delete", "vm.compensate_create",
            "maint.sync_core", "maint.sync_vm_states", "maint.reap_jobs"} <= names
    assert app is not None
