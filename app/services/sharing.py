"""VM 공유 초대 (WEB-BE finish_shared_user_feature 규칙 그대로, 채널만 user:{id}:events)."""
from __future__ import annotations

from datetime import timedelta

from app.db.models_web import VmSharedUser
from app.domain.enums import ShareStatus
from app.domain.errors import InvalidRequestError, NotFoundError, PermissionDeniedError
from app.infra.clock import Clock
from app.infra.events import EventPublisher
from app.infra.vm_state import VmListCache
from app.repositories.uow import UnitOfWork, UnitOfWorkFactory
from app.services.access import VmAccessPolicy

INVITE_TTL = timedelta(days=7)


def iso(dt) -> str | None:
    return dt.isoformat() if dt else None


class InvitationQuery:
    """초대 + 관리자 변경 요청 목록 (REST 조회와 SSE snapshot이 함께 쓴다)."""

    @staticmethod
    def pending_requests(uow: UnitOfWork, user_id: str) -> list[dict]:
        shared = [{"request_type": "shared_user_invitation", "vm_id": entry.vm_id, "vm_name": vm.vm_name,
                   "owner_name": owner.username, "owner_email": owner.email, "status": entry.status,
                   "invited_at": iso(entry.created_at)}
                  for entry, vm, owner in uow.shares.invitations_for(user_id)]
        admin = [{"request_type": "admin_change_request", "vm_id": req.vm_id, "vm_name": vm.vm_name,
                  "old_admin_name": old.username, "old_admin_email": old.email, "requested_at": iso(req.created_at)}
                 for req, vm, old in uow.admin_changes.pending_for_new_admin(user_id)]
        return shared + admin


class SharingService:
    def __init__(self, uow_factory: UnitOfWorkFactory, publisher: EventPublisher, clock: Clock,
                 list_cache: VmListCache, policy: VmAccessPolicy | None = None):
        self._uow, self._publisher, self._clock, self._cache = uow_factory, publisher, clock, list_cache
        self._policy = policy or VmAccessPolicy()

    def invite(self, owner_id: str, vm_id: str, email: str) -> str:
        with self._uow() as uow:
            vm = self._policy.load(uow, vm_id)
            self._policy.require_owner(vm, owner_id, "Only admin can invite shared users")
            invitee = uow.users.by_email(email)
            if invitee is None:
                raise NotFoundError("User not found")
            if invitee.id == owner_id:
                raise InvalidRequestError("Cannot invite yourself")
            now = self._clock.now()
            existing = uow.shares.find(vm_id, invitee.id)
            if existing is not None:
                if existing.status in (ShareStatus.PENDING.value, ShareStatus.ACCEPTED.value):
                    raise InvalidRequestError("User already invited or accepted")
                existing.status, existing.created_at = ShareStatus.PENDING.value, now
                msg = "Re-invitation sent (pending)"
            else:
                uow.shares.add(VmSharedUser(vm_id=vm_id, user_id=invitee.id, status=ShareStatus.PENDING.value,
                                            created_at=now))
                msg = "Invitation sent (pending)"
            owner = uow.users.get(owner_id)
            payload = {"vm_id": vm_id, "vm_name": vm.vm_name, "owner_name": owner.username if owner else None,
                       "owner_email": owner.email if owner else None, "status": "pending",
                       "invited_at": now.isoformat()}
            invitee_id = invitee.id
            uow.commit()
        self._publisher.publish(invitee_id, "invitation", payload)
        return msg

    def pending_requests(self, user_id: str) -> list[dict]:
        with self._uow() as uow:
            return InvitationQuery.pending_requests(uow, user_id)

    def accept(self, user_id: str, vm_id: str) -> None:
        with self._uow() as uow:
            entry = uow.shares.find(vm_id, user_id, ShareStatus.PENDING)
            if entry is None:
                raise NotFoundError("Pending invitation not found")
            if entry.created_at and entry.created_at < self._clock.now() - INVITE_TTL:
                entry.status = ShareStatus.REJECTED.value
                uow.commit()
                raise InvalidRequestError("Invitation expired and automatically rejected")
            entry.status = ShareStatus.ACCEPTED.value
            uow.commit()
        self._cache.invalidate([user_id])

    def reject(self, user_id: str, vm_id: str) -> None:
        with self._uow() as uow:
            entry = uow.shares.find(vm_id, user_id, ShareStatus.PENDING)
            if entry is None:
                raise NotFoundError("Pending invitation not found")
            entry.status = ShareStatus.REJECTED.value
            uow.commit()

    def leave(self, user_id: str, vm_id: str) -> None:
        with self._uow() as uow:
            vm = self._policy.load(uow, vm_id)
            if vm.owner_id == user_id:
                raise InvalidRequestError("Owner cannot leave. Use admin transfer instead.")
            entry = uow.shares.find(vm_id, user_id)
            if entry is None:
                raise NotFoundError("You are not a shared user of this VM")
            uow.shares.delete(entry)
            uow.commit()
        self._cache.invalidate([user_id])

    def remove(self, owner_id: str, vm_id: str, email: str) -> None:
        with self._uow() as uow:
            vm = self._policy.load(uow, vm_id)
            self._policy.require_owner(vm, owner_id, "Only admin can remove shared users")
            user = uow.users.by_email(email)
            if user is None:
                raise NotFoundError("User not found")
            entry = uow.shares.find(vm_id, user.id)
            if entry is None:
                raise NotFoundError("Shared user not found")
            uow.shares.delete(entry)
            removed = user.id
            uow.commit()
        self._cache.invalidate([removed])

    def list_shared(self, user_id: str, vm_id: str) -> dict:
        with self._uow() as uow:
            vm = self._policy.load(uow, vm_id)
            if not uow.shares.is_member(vm, user_id):
                raise PermissionDeniedError("You are not allowed to see shared users")
            admin = uow.users.get(vm.owner_id)
            return {
                "admin": {"username": admin.username if admin else None, "email": admin.email if admin else None,
                          "is_me": vm.owner_id == user_id},
                "shared_users": [{"username": u.username, "email": u.email, "status": u.status,
                                  "invited_at": iso(u.created_at), "is_me": u.id == user_id}
                                 for u in uow.shares.users_of(vm_id)],
            }
