"""웹 콘솔 접속 (Guacamole 토큰)."""
from __future__ import annotations

from app.clients.guacamole import GuacamoleError, GuacamoleTokenIssuer
from app.domain.enums import VmState
from app.domain.errors import ConflictError, NotFoundError, UpstreamError
from app.repositories.uow import UnitOfWorkFactory
from app.services.access import VmAccessPolicy


class ConsoleService:
    def __init__(self, uow_factory: UnitOfWorkFactory, issuer: GuacamoleTokenIssuer, public_url: str,
                 policy: VmAccessPolicy | None = None):
        self._uow, self._issuer, self._public_url = uow_factory, issuer, public_url
        self._policy = policy or VmAccessPolicy()

    def connect_url(self, user_id: str, vm_id: str) -> str:
        with self._uow() as uow:
            vm = self._policy.load(uow, vm_id)
            self._policy.require_member(uow, vm, user_id)
            if vm.state not in (VmState.RUNNING.value, VmState.STOPPED.value):
                raise ConflictError(f"VM is {vm.state}")
            info = uow.instances.get(vm_id)
            if info is None or not info.guac_pass:
                raise NotFoundError("Console credentials not found")
            password = info.guac_pass
        try:
            token = self._issuer.issue(vm_id, password)
        except GuacamoleError as e:
            raise UpstreamError(f"Guacamole error: {e}") from e
        return f"{self._public_url}?token={token}"
