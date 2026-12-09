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


def test_beat_schedule_is_dynamic():
    """R-02': Core 목록은 DB가 원천이라 beat에는 Core별 항목이 없다"""
    app = build_celery(make_settings())
    sched = app.conf.beat_schedule
    assert not any(k.startswith("sync-core-") for k in sched)
    assert sched["fanout-core-sync"]["task"] == "maint.fanout_core_sync"
    assert sched["fanout-core-sync"]["schedule"] == timedelta(seconds=30)
    assert sched["fanout-vm-sync"]["schedule"] == timedelta(seconds=60)
    assert sched["ensure-core-queues"]["task"] == "maint.ensure_core_queues"
    assert sched["reap-jobs"]["task"] == "maint.reap_jobs"
    assert all(v["options"]["queue"] == "maintenance" for v in sched.values())


def test_fanout_sends_per_core(seed):
    """R-04"""
    from app.workers.maintenance_fanout import CoreFanout
    app = FakeCelery()
    with seed.web_db.session() as s:
        from app.db.models_web import CoreHost
        s.get(CoreHost, "core2").status = "removed"
        s.commit()
    CoreFanout(seed.uow_factory, app).send("maint.sync_core")
    assert [(n, a, o["queue"]) for n, a, o in app.sent] == [("maint.sync_core", ["core1"], "maintenance")]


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
            "maint.sync_core", "maint.sync_vm_states", "maint.reap_jobs", "maint.fanout_core_sync",
            "maint.fanout_vm_sync", "maint.ensure_core_queues"} <= names
    assert app is not None
