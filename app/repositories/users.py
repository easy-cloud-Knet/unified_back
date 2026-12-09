from __future__ import annotations

from datetime import datetime

from sqlalchemy import or_, select

from app.db.models_web import User, VerificationCode
from app.repositories.base import Repository


class UserRepository(Repository):
    def get(self, user_id: str) -> User | None:
        return self._s.get(User, user_id)

    def by_email(self, email: str) -> User | None:
        return self._s.scalar(select(User).where(User.email == email))

    def exists_username_or_email(self, username: str, email: str) -> bool:
        return self._s.scalar(select(User.id).where(or_(User.username == username, User.email == email))) is not None


class VerificationCodeRepository(Repository):
    def replace(self, email: str, code: str, expires_at: datetime) -> None:
        self._s.query(VerificationCode).filter(VerificationCode.email == email).delete()
        self._s.flush()
        self._s.add(VerificationCode(email=email, code=code, expires_at=expires_at))

    def find_valid(self, email: str, now: datetime) -> VerificationCode | None:
        return self._s.scalar(select(VerificationCode).where(VerificationCode.email == email,
                                                             VerificationCode.expires_at > now))
