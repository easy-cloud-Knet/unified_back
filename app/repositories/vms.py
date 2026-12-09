from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.orm import aliased

from app.db.models_web import User, VirtualMachine, VmAdminChangeRequest, VmSharedUser
from app.domain.enums import AdminChangeStatus, ShareStatus, VmState
from app.repositories.base import Repository


class VmRepository(Repository):
    def get(self, vm_id: str) -> VirtualMachine | None:
        return self._s.get(VirtualMachine, vm_id)

    def get_for_update(self, vm_id: str) -> VirtualMachine | None:
        return self._s.scalar(select(VirtualMachine).where(VirtualMachine.vm_id == vm_id).with_for_update())

    def visible_for(self, user_id: str) -> list[tuple[VirtualMachine, str]]:
        """(vm, role) 목록. role은 기존 FE 호환 값 admin/user. 삭제된 VM은 제외."""
        alive = VirtualMachine.state != VmState.DELETED.value
        owned = self._s.scalars(select(VirtualMachine).where(VirtualMachine.owner_id == user_id, alive)).all()
        shared = self._s.scalars(
            select(VirtualMachine)
            .join(VmSharedUser, VmSharedUser.vm_id == VirtualMachine.vm_id)
            .where(VmSharedUser.user_id == user_id, VmSharedUser.status == ShareStatus.ACCEPTED.value,
                   VirtualMachine.owner_id != user_id, alive)
        ).all()
        return [(v, "admin") for v in owned] + [(v, "user") for v in shared]

    def on_core(self, core_id: str) -> list[VirtualMachine]:
        return list(self._s.scalars(select(VirtualMachine).where(VirtualMachine.core_id == core_id,
                                                                 VirtualMachine.state != VmState.DELETED.value)))

    def state_counts(self, core_id: str) -> dict[str, int]:
        rows = self._s.execute(select(VirtualMachine.state, func.count()).where(
            VirtualMachine.core_id == core_id, VirtualMachine.state != VmState.DELETED.value)
            .group_by(VirtualMachine.state))
        return {state: n for state, n in rows}

    def audience(self, vm_id: str) -> list[str]:
        """이벤트를 받을 사용자: owner + accepted 공유자."""
        vm = self.get(vm_id)
        if vm is None:
            return []
        shared = self._s.scalars(select(VmSharedUser.user_id).where(
            VmSharedUser.vm_id == vm_id, VmSharedUser.status == ShareStatus.ACCEPTED.value)).all()
        return list(dict.fromkeys([vm.owner_id, *shared]))


class SharedUserRepository(Repository):
    def find(self, vm_id: str, user_id: str, status: ShareStatus | None = None) -> VmSharedUser | None:
        q = select(VmSharedUser).where(VmSharedUser.vm_id == vm_id, VmSharedUser.user_id == user_id)
        if status is not None:
            q = q.where(VmSharedUser.status == status.value)
        return self._s.scalar(q)

    def is_member(self, vm: VirtualMachine, user_id: str) -> bool:
        return vm.owner_id == user_id or self.find(vm.vm_id, user_id, ShareStatus.ACCEPTED) is not None

    def users_of(self, vm_id: str):
        return self._s.execute(
            select(User.id, User.username, User.email, VmSharedUser.status, VmSharedUser.created_at)
            .join(VmSharedUser, User.id == VmSharedUser.user_id)
            .where(VmSharedUser.vm_id == vm_id)
        ).all()

    def invitations_for(self, user_id: str):
        owner = aliased(User)
        return self._s.execute(
            select(VmSharedUser, VirtualMachine, owner)
            .join(VirtualMachine, VmSharedUser.vm_id == VirtualMachine.vm_id)
            .join(owner, VirtualMachine.owner_id == owner.id)
            .where(VmSharedUser.user_id == user_id)
            .order_by(VmSharedUser.created_at.desc())
        ).all()


class AdminChangeRepository(Repository):
    def pending_for_vm(self, vm_id: str) -> VmAdminChangeRequest | None:
        return self._s.scalar(select(VmAdminChangeRequest).where(
            VmAdminChangeRequest.vm_id == vm_id, VmAdminChangeRequest.status == AdminChangeStatus.PENDING.value))

    def latest_for_vm(self, vm_id: str) -> VmAdminChangeRequest | None:
        return self._s.scalar(select(VmAdminChangeRequest).where(VmAdminChangeRequest.vm_id == vm_id)
                              .order_by(VmAdminChangeRequest.created_at.desc(), VmAdminChangeRequest.id.desc())
                              .limit(1))

    def pending_for_new_admin(self, user_id: str):
        old_admin = aliased(User)
        return self._s.execute(
            select(VmAdminChangeRequest, VirtualMachine, old_admin)
            .join(VirtualMachine, VmAdminChangeRequest.vm_id == VirtualMachine.vm_id)
            .join(old_admin, VmAdminChangeRequest.old_admin_id == old_admin.id)
            .where(VmAdminChangeRequest.new_admin_id == user_id,
                   VmAdminChangeRequest.status == AdminChangeStatus.PENDING.value)
            .order_by(VmAdminChangeRequest.created_at.desc())
        ).all()

