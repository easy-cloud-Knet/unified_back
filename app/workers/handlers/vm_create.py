"""VM 생성 Saga: cms → guac → redis → core → persisted. 실패 시 역순 보상."""
from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass

from app.clients.cms import CmsGateway
from app.clients.core import (
    CoreBadRequestError,
    CoreConflictError,
    CoreError,
    CoreHttpError,
    CoreNotFoundError,
    CoreUnavailableError,
)
from app.clients.guacamole import GuacamoleProvisioner
from app.domain.enums import JobOp, JobState, VmState
from app.infra.ssh_keys import SshKeyGenerator
from app.infra.vm_state import VmRuntimeState
from app.repositories.uow import UnitOfWork
from app.services.subnet import SubnetAllocator
from app.workers.handlers.base import (
    JobContext,
    JobRunner,
    PermanentJobError,
    TransientJobError,
    WorkerDeps,
)

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class VmUserTemplate:
    """Core cloud-init 기본 사용자 (WEB-BE sys_user)."""
    name: str
    groups: str
    password: str


@dataclass(frozen=True)
class CreateSpec:
    vm_id: str
    os_name: str
    vcpu: int
    mem_gib: int
    disk_gib: int
    core_idx: int


class CreateStep(ABC):
    name: str

    def __init__(self, saga: "VmCreateSaga"):
        self.saga = saga

    @abstractmethod
    def run(self, ctx: JobContext, spec: CreateSpec) -> None: ...

    @abstractmethod
    def undo(self, ctx: JobContext, spec: CreateSpec) -> None: ...

    def needs_undo(self, ctx: JobContext) -> bool:
        return self.name in ctx.checkpoint.get("done", [])


class CmsStep(CreateStep):
    name = "cms"

    def run(self, ctx, spec):
        if ctx.checkpoint.get("ip"):
            return  # CMS는 호출마다 새 IP를 주므로 다시 부르지 않는다
        try:
            alloc = self.saga.subnets.allocate_new_subnet()
        except Exception as e:  # noqa: BLE001
            raise TransientJobError(f"CMS allocation failed: {e}") from e
        ctx.checkpoint.update(ip=alloc.ip, mac=alloc.mac_addr, sdn_uuid=alloc.sdn_uuid)

    def undo(self, ctx, spec):
        if ctx.checkpoint.get("ip"):
            self.saga.cms.release(ctx.checkpoint["ip"])


class GuacamoleStep(CreateStep):
    name = "guac"

    def run(self, ctx, spec):
        if ctx.checkpoint.get("guac_password"):
            return
        keys = self.saga.keygen.generate()
        try:
            password = self.saga.guac.configure(self.saga.vm_user.name, spec.vm_id, ctx.checkpoint["ip"],
                                                keys.private_key_pem)
        except Exception as e:  # noqa: BLE001
            raise TransientJobError(f"Guacamole provisioning failed: {e}") from e
        ctx.checkpoint.update(guac_password=password, public_key=keys.public_key_openssh)

    def undo(self, ctx, spec):
        self.saga.guac.cleanup(spec.vm_id)


class RedisStep(CreateStep):
    name = "redis"

    def run(self, ctx, spec):
        self.saga.d.states.put(VmRuntimeState(uuid=spec.vm_id, status="unknown", time=0, ip=ctx.checkpoint["ip"],
                                              cpu=spec.vcpu, memory=spec.mem_gib, disk=spec.disk_gib))

    def undo(self, ctx, spec):
        self.saga.d.states.delete(spec.vm_id)


class CoreStep(CreateStep):
    name = "core"

    def payload(self, ctx: JobContext, spec: CreateSpec) -> dict:
        user = self.saga.vm_user
        return {
            "domName": spec.vm_id,
            "uuid": spec.vm_id,
            "os": spec.os_name,
            "hwInfo": {"cpu": spec.vcpu, "memory": spec.mem_gib, "disk": spec.disk_gib},
            "network": {"ips": [ctx.checkpoint["ip"]], "NetType": 0},
            "users": [{"name": user.name, "groups": user.groups, "passWord": user.password,
                       "ssh": [ctx.checkpoint["public_key"]]}],
            "sdnUUID": ctx.checkpoint["sdn_uuid"],
            "macAddr": ctx.checkpoint["mac"],
        }

    def run(self, ctx, spec):
        core = self.saga.core(ctx)
        if ctx.checkpoint.get("core_attempted") and self._exists(core, spec.vm_id):
            return  # 이전 시도가 실제로는 성공했음
        ctx.checkpoint["core_attempted"] = True
        self.saga.save_checkpoint(ctx)
        try:
            core.create_vm(self.payload(ctx, spec))
        except CoreConflictError:
            log.info("createVM 409 for %s: already exists, treating as success", spec.vm_id)
        except CoreUnavailableError as e:
            if not self._exists(core, spec.vm_id):
                raise TransientJobError(f"Core unavailable during createVM: {e}") from e
        except CoreBadRequestError as e:
            raise PermanentJobError(f"Core rejected createVM: {e.describe()}") from e
        except CoreHttpError as e:
            raise TransientJobError(f"Core createVM failed: {e.describe()}") from e

    @staticmethod
    def _exists(core, vm_id: str) -> bool:
        try:
            return core.domain_exists(vm_id)
        except CoreError as e:
            raise TransientJobError(f"Core unavailable while checking domain: {e}") from e

    def needs_undo(self, ctx):
        return bool(ctx.checkpoint.get("core_attempted"))

    def undo(self, ctx, spec):
        try:
            self.saga.core(ctx).delete_vm(spec.vm_id, 0)
        except CoreNotFoundError:
            pass


class PersistStep(CreateStep):
    name = "persisted"

    def run(self, ctx, spec):
        with self.saga.d.uow_factory() as uow:
            uow.instances.upsert(spec.vm_id, ctx.checkpoint["ip"], ctx.checkpoint["guac_password"], spec.mem_gib,
                                 spec.vcpu, spec.disk_gib, spec.core_idx)
            uow.commit()

    def undo(self, ctx, spec):
        with self.saga.d.uow_factory() as uow:
            uow.instances.remove(spec.vm_id)
            uow.commit()


class VmCreateSaga(JobRunner):
    STEP_TYPES = (CmsStep, GuacamoleStep, RedisStep, CoreStep, PersistStep)

    def __init__(self, deps: WorkerDeps, cms: CmsGateway, subnets: SubnetAllocator, guac: GuacamoleProvisioner,
                 keygen: SshKeyGenerator, vm_user: VmUserTemplate):
        super().__init__(deps)
        self.cms, self.subnets, self.guac, self.keygen, self.vm_user = cms, subnets, guac, keygen, vm_user
        self.steps = [t(self) for t in self.STEP_TYPES]

    @property
    def op(self) -> JobOp:
        return JobOp.CREATE

    def load_spec(self, ctx: JobContext) -> CreateSpec:
        with self.d.uow_factory() as uow:
            vm = uow.vms.get(ctx.vm_id)
            itype = uow.catalog.instance_type(vm.instance_type)
            os_image = uow.catalog.os_image(vm.os)
            host = uow.cores.get(ctx.core_id)
            if itype is None or os_image is None or host is None:
                raise PermanentJobError("instance type, os or core not found")
            return CreateSpec(ctx.vm_id, os_image.name, itype.vcpu, itype.ram, itype.disk, host.idx)

    def execute(self, ctx: JobContext) -> None:
        spec = self.load_spec(ctx)
        done = ctx.checkpoint.setdefault("done", [])
        for step in self.steps:
            if step.name in done:
                continue
            step.run(ctx, spec)
            done.append(step.name)
            self.save_checkpoint(ctx, step=step.name)

    def compensate(self, ctx: JobContext, error: str) -> None:
        self.undo_all(ctx)

    def undo_all(self, ctx: JobContext) -> None:
        if ctx.checkpoint.get("compensated"):
            return
        spec = self.load_spec(ctx)
        for step in reversed(self.steps):
            if step.needs_undo(ctx):
                try:
                    step.undo(ctx, spec)
                except Exception as e:  # noqa: BLE001 - 보상은 끝까지 진행하고 로그로 남긴다
                    log.error("compensation %s failed for %s: %s", step.name, ctx.vm_id, e)
        ctx.checkpoint["compensated"] = True

    def on_success(self, uow: UnitOfWork, ctx: JobContext) -> VmState | None:
        return VmState.RUNNING

    def on_failure(self, uow: UnitOfWork, ctx: JobContext) -> VmState | None:
        self.release_reservation(uow, ctx)
        return VmState.FAILED


class VmCreateCompensator(VmCreateSaga):
    """Core 콜백이 생성 실패를 늦게 알렸을 때 이미 끝난 생성을 되돌린다 (job은 이미 failed)."""

    @property
    def policy_key(self) -> str:
        return "compensate_create"

    def handle(self, job_id: str, final_attempt: bool = True) -> bool:
        with self.d.uow_factory() as uow:
            job = uow.jobs.get(job_id)
            if job is None or job.state != JobState.FAILED.value:
                return False
            ctx = JobContext.of(job)
        if ctx.checkpoint.get("compensated") and ctx.checkpoint.get("reservation_released"):
            return False
        with self.d.lock.hold(f"lock:vm:{ctx.vm_id}", self.policy.lock_ttl):
            self.undo_all(ctx)
            with self.d.uow_factory() as uow:
                self.release_reservation(uow, ctx)
                uow.jobs.get(ctx.job_id).checkpoint = dict(ctx.checkpoint)
                uow.commit()
        return True
