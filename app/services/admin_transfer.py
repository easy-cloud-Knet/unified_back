"""VM 관리자(owner) 이전 — 이메일 코드 확인 후 확정."""
from __future__ import annotations

from app.db.models_web import VmAdminChangeRequest
from app.domain.enums import AdminChangeStatus
from app.domain.errors import InvalidRequestError, NotFoundError, PermissionDeniedError
from app.infra.clock import Clock
from app.infra.events import EventPublisher
from app.infra.vm_state import VmListCache
from app.repositories.uow import UnitOfWorkFactory
from app.services.accounts import VerificationService
from app.services.access import VmAccessPolicy
from app.services.sharing import INVITE_TTL, iso


class AdminTransferService:
    def __init__(self, uow_factory: UnitOfWorkFactory, verification: VerificationService,
                 publisher: EventPublisher, clock: Clock, list_cache: VmListCache,
                 policy: VmAccessPolicy | None = None):
        self._uow, self._verification, self._publisher = uow_factory, verification, publisher
        self._clock, self._cache = clock, list_cache
        self._policy = policy or VmAccessPolicy()

    def request(self, owner_id: str, vm_id: str, new_admin_email: str) -> str:
        with self._uow() as uow:
            vm = uow.vms.get(vm_id)
            if vm is None or vm.owner_id != owner_id:
                raise PermissionDeniedError("Only current admin can request admin change")
            new_admin = uow.users.by_email(new_admin_email)
            if new_admin is None:
                raise NotFoundError("New admin user not found")
            if uow.admin_changes.pending_for_vm(vm_id) is not None:
                raise InvalidRequestError("There is already a pending admin change request")
            now = self._clock.now()
            uow.admin_changes.add(VmAdminChangeRequest(vm_id=vm_id, old_admin_id=owner_id, new_admin_id=new_admin.id,
                                                       status=AdminChangeStatus.PENDING.value, created_at=now))
            old_admin = uow.users.get(owner_id)
            payload = {"vm_id": vm_id, "vm_name": vm.vm_name,
                       "old_admin_name": old_admin.username if old_admin else None,
                       "old_admin_email": old_admin.email if old_admin else None, "requested_at": now.isoformat()}
            target_id, target_email = new_admin.id, new_admin.email
            uow.commit()
        self._verification.send_code(target_email)
        self._publisher.publish(target_id, "admin_req", payload)
        return target_email

    def verify(self, user_id: str, vm_id: str, code: str) -> None:
        with self._uow() as uow:
            req = self._pending_checked(uow, vm_id)
            if req.new_admin_id != user_id:
                raise PermissionDeniedError("Only the invited admin can verify")
            new_admin = uow.users.get(user_id)
            email, old_owner = new_admin.email, req.old_admin_id
        if not self._verification.verify(email, code):
            raise InvalidRequestError("Invalid verification code")
        with self._uow() as uow:
            vm = uow.vms.get(vm_id)
            if vm is None:
                raise NotFoundError("VM not found")
            req = uow.admin_changes.pending_for_vm(vm_id)
            vm.owner_id = user_id
            req.status = AdminChangeStatus.VERIFIED.value
            uow.commit()
        self._cache.invalidate([user_id, old_owner])

    def reject(self, user_id: str, vm_id: str) -> None:
        with self._uow() as uow:
            req = self._pending_checked(uow, vm_id)
            if req.new_admin_id != user_id:
                raise PermissionDeniedError("Only the invited admin can reject")
            req.status = AdminChangeStatus.REJECTED.value
            uow.commit()

    def latest(self, user_id: str, vm_id: str) -> dict:
        with self._uow() as uow:
            vm = self._policy.load(uow, vm_id)
            req = uow.admin_changes.latest_for_vm(vm_id)
            is_party = req is not None and user_id in (req.new_admin_id, req.old_admin_id)
            if not is_party:
                self._policy.require_member(uow, vm, user_id)
            if req is None:
                return {"msg": "No admin change request"}
            return {"vm_id": req.vm_id, "old_admin_id": req.old_admin_id, "new_admin_id": req.new_admin_id,
                    "status": req.status, "requested_at": iso(req.created_at)}

    def _pending_checked(self, uow, vm_id: str) -> VmAdminChangeRequest:
        req = uow.admin_changes.pending_for_vm(vm_id)
        if req is None:
            raise NotFoundError("No pending admin change request found")
        if req.created_at and req.created_at < self._clock.now() - INVITE_TTL:
            req.status = AdminChangeStatus.REJECTED.value
            uow.commit()
            raise InvalidRequestError("Admin change request expired and rejected")
        return req
