"""비밀번호 해시와 JWT (WEB-BE app/utils/auth.py, verification.py 이식)."""
from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import timedelta, timezone

from jose import ExpiredSignatureError, JWTError, jwt
from passlib.context import CryptContext

from app.domain.errors import AuthenticationError, PermissionDeniedError
from app.infra.clock import Clock, SystemClock


class PasswordHasher(ABC):
    @abstractmethod
    def hash(self, password: str) -> str: ...

    @abstractmethod
    def verify(self, password: str, hashed: str) -> bool: ...


class BcryptPasswordHasher(PasswordHasher):
    def __init__(self):
        self._ctx = CryptContext(schemes=["bcrypt"], deprecated="auto")

    def hash(self, password: str) -> str:
        return self._ctx.hash(password)

    def verify(self, password: str, hashed: str) -> bool:
        try:
            return self._ctx.verify(password, hashed)
        except ValueError:
            return False


class TokenService:
    ALGORITHM = "HS256"

    def __init__(self, secret: str, refresh_secret: str, clock: Clock | None = None,
                 access_ttl: timedelta = timedelta(hours=6), refresh_ttl: timedelta = timedelta(days=7)):
        self._secret, self._refresh_secret = secret, refresh_secret
        self._clock = clock or SystemClock()
        self._access_ttl, self._refresh_ttl = access_ttl, refresh_ttl

    def create_access_token(self, user_id: str) -> str:
        return self._encode(user_id, self._secret, self._access_ttl)

    def create_refresh_token(self, user_id: str) -> str:
        return self._encode(user_id, self._refresh_secret, self._refresh_ttl)

    def decode_access_token(self, token: str) -> str:
        return self._decode(token, self._secret, "Token has expired", "Invalid authentication token")

    def decode_refresh_token(self, token: str) -> str:
        return self._decode(token, self._refresh_secret, "Refresh token has expired. Please log in again.",
                            "Invalid refresh token")

    def _encode(self, user_id: str, secret: str, ttl: timedelta) -> str:
        exp = self._clock.now().replace(tzinfo=timezone.utc) + ttl
        return jwt.encode({"user_id": user_id, "exp": exp}, secret, algorithm=self.ALGORITHM)

    def _decode(self, token: str, secret: str, expired_msg: str, invalid_msg: str) -> str:
        try:
            # 만료는 주입된 Clock 기준으로 직접 검사한다 (테스트·시계 일관성)
            payload = jwt.decode(token, secret, algorithms=[self.ALGORITHM], options={"verify_exp": False})
        except ExpiredSignatureError as e:
            raise AuthenticationError(expired_msg) from e
        except JWTError as e:
            raise AuthenticationError(invalid_msg) from e
        exp = payload.get("exp")
        if not isinstance(exp, (int, float)) or exp <= self._clock.timestamp():
            raise AuthenticationError(expired_msg)
        user_id = payload.get("user_id")
        if not user_id:
            raise PermissionDeniedError("Invalid token: user_id missing")
        return str(user_id)
