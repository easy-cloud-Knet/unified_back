"""관리자 판별과 관리자 알림 (07-core-lifecycle.md 0장: ADMIN_EMAILS 기반)."""
from __future__ import annotations

import logging

from app.domain.errors import PermissionDeniedError
from app.infra.clock import Clock
from app.infra.email import EmailSender
from app.infra.events import EventPublisher
from app.repositories.uow import UnitOfWorkFactory

log = logging.getLogger(__name__)


class AdminDirectory:
    def __init__(self, uow_factory: UnitOfWorkFactory, admin_emails: list[str]):
        self._uow, self._emails = uow_factory, [e.lower() for e in admin_emails]

    @property
    def emails(self) -> list[str]:
        return list(self._emails)

    def is_admin(self, user_id: str) -> bool:
        with self._uow() as uow:
            user = uow.users.get(user_id)
            return user is not None and user.email.lower() in self._emails

    def require_admin(self, user_id: str) -> str:
        if not self.is_admin(user_id):
            raise PermissionDeniedError("Admin only")
        return user_id

    def user_ids(self) -> list[str]:
        with self._uow() as uow:
            return [u.id for u in uow.users.by_emails(self._emails)]


class AdminNotifier:
    """관리자 전원에게 SSE `core.alert` 를 보내고, 조치가 필요한 종류는 메일도 보낸다."""

    EMAIL_KINDS = frozenset({"disconnected", "mismatch", "replaced", "decommission_requested"})
    SUBJECTS = {
        "disconnected": "[Doddle] Core 연결 끊김",
        "mismatch": "[Doddle] Core 재연결 거부 (VM 목록 불일치)",
        "replaced": "[Doddle] Core가 새 Core로 등록됨",
        "decommission_requested": "[Doddle] Core 삭제 요청 - VM 처리 선택 필요",
    }

    def __init__(self, directory: AdminDirectory, publisher: EventPublisher, email: EmailSender, clock: Clock):
        self._dir, self._publisher, self._email, self._clock = directory, publisher, email, clock

    def notify(self, kind: str, core_id: str, message: str, **extra) -> None:
        data = {"kind": kind, "core_id": core_id, "message": message, "at": self._clock.now().isoformat(), **extra}
        try:
            self._publisher.publish_many(self._dir.user_ids(), "core.alert", data)
        except Exception as e:  # noqa: BLE001 - 알림 실패가 수명주기 처리를 막지 않게
            log.warning("core.alert publish failed: %s", e)
        if kind in self.EMAIL_KINDS:
            subject = self.SUBJECTS.get(kind, f"[Doddle] Core {kind}")
            for email in self._dir.emails:
                self._email.send_notice(email, subject, f"Core {core_id}: {message}")
        log.info("admin alert %s %s: %s", kind, core_id, message)
