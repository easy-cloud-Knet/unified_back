"""VM 조회 (HTTP 유지 경로): DB 메타데이터 + Redis 런타임 상태를 합친다."""
from __future__ import annotations

from datetime import datetime, timezone

from app.db.models_web import VirtualMachine, VmJob
from app.domain.errors import NotFoundError, PermissionDeniedError
from app.infra.clock import Clock
from app.infra.vm_state import VmListCache, VmRuntimeState, VmStateStore
from app.repositories.uow import UnitOfWork, UnitOfWorkFactory
from app.services.access import VmAccessPolicy


def format_uptime(now_ts: int, since_ts: int | None) -> str:
    if not since_ts:
        return "0H"
    delta = datetime.fromtimestamp(now_ts, timezone.utc) - datetime.fromtimestamp(since_ts, timezone.utc)
    return f"{delta.days}D {delta.seconds // 3600}H"


def job_view(job: VmJob) -> dict:
    return {"job_id": job.id, "vm_uuid": job.vm_uuid, "op": job.op, "state": job.state, "step": job.step,
            "error": job.error, "attempts": job.attempts,
            "created_at": job.created_at.isoformat() if job.created_at else None,
            "updated_at": job.updated_at.isoformat() if job.updated_at else None}


class VmQueryService:
    def __init__(self, uow_factory: UnitOfWorkFactory, states: VmStateStore, list_cache: VmListCache,
                 clock: Clock, policy: VmAccessPolicy | None = None):
        self._uow, self._states, self._cache, self._clock = uow_factory, states, list_cache, clock
        self._policy = policy or VmAccessPolicy()

    def options(self) -> dict:
        with self._uow() as uow:
            return {
                "instance_types": [{"id": i.id, "typename": i.typename, "vcpu": i.vcpu, "ram": i.ram, "dsk": i.disk}
                                   for i in uow.catalog.instance_types()],
                "os": [{"id": o.id, "name": o.name} for o in uow.catalog.os_images()],
            }

    def list_for_user(self, user_id: str) -> list[dict]:
        rows = self._cache.get(user_id)
        if rows is None:
            rows = self._load_rows(user_id)
            self._cache.set(user_id, rows)
        states = self._states.get_many([r["vm_id"] for r in rows])
        now_ts = self._clock.timestamp()
        result = []
        for row, st in zip(rows, states):
            result.append({
                "vm_id": row["vm_id"], "vm_name": row["vm_name"], "is_owner": row["is_owner"],
                "instance_type": row["instance_type"], "os": row["os"],
                "ip": st.ip if st else None, "status": st.status if st else "unknown",
                "state": row["state"], "current_job_id": row["current_job_id"], "error": row["error"],
                "uptime": format_uptime(now_ts, st.time if st else None),
            })
        return result

    def detail(self, user_id: str, vm_id: str) -> dict:
        with self._uow() as uow:
            vm = self._policy.load(uow, vm_id)
            self._policy.require_member(uow, vm, user_id)
            itype = uow.catalog.instance_type(vm.instance_type)
            os_image = uow.catalog.os_image(vm.os)
            st = self._states.get(vm_id) or VmRuntimeState(uuid=vm_id)
            return {
                "vm_id": vm.vm_id, "vm_name": vm.vm_name, "status": st.status, "state": vm.state,
                "current_job_id": self._active_job_id(uow, vm), "error": vm.error,
                "os": os_image.name if os_image else None,
                "instance_type": itype.typename if itype else None,
                "resources": {"vcpu": itype.vcpu if itype else None, "ram": itype.ram if itype else None,
                              "disk": itype.disk if itype else None},
                "network": {"ip": st.ip},
                "time_info": {
                    "start_time": vm.created_at.strftime("%Y-%m-%d %H:%M:%S") if vm.created_at else None,
                    "uptime": format_uptime(self._clock.timestamp(), st.time or None),
                },
            }

    def job(self, user_id: str, job_id: str) -> dict:
        with self._uow() as uow:
            job = uow.jobs.get(job_id)
            if job is None:
                raise NotFoundError("Job not found")
            vm = uow.vms.get(job.vm_uuid)
            if vm is None or not uow.shares.is_member(vm, user_id):
                raise PermissionDeniedError("You are not allowed to see this job")
            return job_view(job)

    # ------------------------------------------------------------ 내부
    def _load_rows(self, user_id: str) -> list[dict]:
        with self._uow() as uow:
            types = {t.id: t.typename for t in uow.catalog.instance_types()}
            oses = {o.id: o.name for o in uow.catalog.os_images()}
            return [{"vm_id": vm.vm_id, "vm_name": vm.vm_name, "is_owner": role,
                     "instance_type": types.get(vm.instance_type), "os": oses.get(vm.os),
                     "state": vm.state, "current_job_id": self._active_job_id(uow, vm), "error": vm.error}
                    for vm, role in uow.vms.visible_for(user_id)]

    @staticmethod
    def _active_job_id(uow: UnitOfWork, vm: VirtualMachine) -> str | None:
        job = uow.jobs.active_for_vm(vm.vm_id)
        return job.id if job else None
