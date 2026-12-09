"""사용자 계정 (WEB-BE app/api/users.py 의 규칙)."""
from __future__ import annotations

import secrets
from dataclasses import dataclass
from datetime import timedelta

from app.db.models_web import User
from app.domain.errors import AuthenticationError, InvalidRequestError, NotFoundError
from app.infra.clock import Clock
from app.infra.email import EmailSender
from app.infra.ids import IdFactory
from app.repositories.uow import UnitOfWorkFactory
from app.services.security import PasswordHasher, TokenService


@dataclass(frozen=True)
class LoginResult:
    access_token: str
    refresh_token: str
    user_id: str
    username: str
    email: str


class VerificationService:
    TTL = timedelta(minutes=10)

    def __init__(self, uow_factory: UnitOfWorkFactory, sender: EmailSender, clock: Clock):
        self._uow, self._sender, self._clock = uow_factory, sender, clock

    def send_code(self, email: str) -> None:
        code = "".join(secrets.choice("0123456789") for _ in range(6))
        with self._uow() as uow:
            uow.codes.replace(email, code, self._clock.now() + self.TTL)
            uow.commit()
        self._sender.send_verification_code(email, code)

    def verify(self, email: str, code: str) -> bool:
        with self._uow() as uow:
            stored = uow.codes.find_valid(email, self._clock.now())
            if stored is None or stored.code != code:
                return False
            uow.codes.delete(stored)
            uow.commit()
            return True


class AuthService:
    def __init__(self, uow_factory: UnitOfWorkFactory, hasher: PasswordHasher, tokens: TokenService):
        self._uow, self._hasher, self._tokens = uow_factory, hasher, tokens

    def login(self, email: str, password: str) -> LoginResult:
        with self._uow() as uow:
            user = uow.users.by_email(email)
            if user is None:
                raise NotFoundError("User not found")
            if not self._hasher.verify(password, user.password):
                raise AuthenticationError("Incorrect password")
            return LoginResult(self._tokens.create_access_token(user.id), self._tokens.create_refresh_token(user.id),
                               user.id, user.username, user.email)

    def token_for_form(self, email: str, password: str) -> str:
        with self._uow() as uow:
            user = uow.users.by_email(email)
            if user is None or not self._hasher.verify(password, user.password):
                raise AuthenticationError("Incorrect email or password")
            return self._tokens.create_access_token(user.id)

    def refresh_access(self, refresh_token: str) -> str:
        return self._tokens.create_access_token(self._tokens.decode_refresh_token(refresh_token))

    def refresh_refresh(self, refresh_token: str) -> str:
        return self._tokens.create_refresh_token(self._tokens.decode_refresh_token(refresh_token))

    def user_from_access_token(self, token: str) -> str:
        return self._tokens.decode_access_token(token)


class AccountService:
    def __init__(self, uow_factory: UnitOfWorkFactory, hasher: PasswordHasher, verification: VerificationService,
                 ids: IdFactory, clock: Clock):
        self._uow, self._hasher, self._verification = uow_factory, hasher, verification
        self._ids, self._clock = ids, clock

    def profile(self, user_id: str) -> dict:
        with self._uow() as uow:
            user = uow.users.get(user_id)
            if user is None:
                raise NotFoundError("User not found")
            return {"id": user.id, "username": user.username, "email": user.email}

    def register(self, username: str, email: str, password: str) -> str:
        with self._uow() as uow:
            if uow.users.exists_username_or_email(username, email):
                raise InvalidRequestError("Username or email already exists")
            user = User(id=self._ids.new_user_id(), username=username, email=email,
                        password=self._hasher.hash(password), created_at=self._clock.now())
            uow.users.add(user)
            try:
                uow.commit()
            except Exception as e:  # noqa: BLE001 - 유니크 경쟁 등
                raise InvalidRequestError("User registration failed") from e
            return user.id

    def change_password(self, user_id: str, email: str, code: str | None, new_password: str) -> None:
        with self._uow() as uow:
            user = uow.users.get(user_id)
            if user is None or user.email != email:
                raise NotFoundError("User not found")
        if code and not self._verification.verify(email, code):
            raise InvalidRequestError("Invalid verification code")
        self._set_password(user_id, new_password)

    def reset_password(self, email: str, code: str, new_password: str) -> None:
        if not self._verification.verify(email, code):
            raise InvalidRequestError("Invalid verification code")
        with self._uow() as uow:
            user = uow.users.by_email(email)
            if user is None:
                raise NotFoundError("User not found")
            user_id = user.id
        self._set_password(user_id, new_password)

    def _set_password(self, user_id: str, new_password: str) -> None:
        with self._uow() as uow:
            uow.users.get(user_id).password = self._hasher.hash(new_password)
            uow.commit()
