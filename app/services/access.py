"""VM 접근 권한 규칙 (owner / member)."""
from __future__ import annotations

from app.db.models_web import VirtualMachine
from app.domain.enums import VmState
from app.domain.errors import NotFoundError, PermissionDeniedError
from app.repositories.uow import UnitOfWork


class VmAccessPolicy:
    @staticmethod
    def load(uow: UnitOfWork, vm_id: str, *, for_update: bool = False) -> VirtualMachine:
        vm = uow.vms.get_for_update(vm_id) if for_update else uow.vms.get(vm_id)
        if vm is None or vm.state == VmState.DELETED.value:
            raise NotFoundError("VM not found")
        return vm

    @staticmethod
    def require_owner(vm: VirtualMachine, user_id: str, detail: str = "Only the VM owner can do this") -> None:
        if vm.owner_id != user_id:
            raise PermissionDeniedError(detail)

    @staticmethod
    def require_member(uow: UnitOfWork, vm: VirtualMachine, user_id: str,
                       detail: str = "You are not allowed to access this VM") -> None:
        if not uow.shares.is_member(vm, user_id):
            raise PermissionDeniedError(detail)
