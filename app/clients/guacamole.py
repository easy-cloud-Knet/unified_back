"""Guacamole 연동 — Control pkg/guacamole(DB 프로비저닝) + client/guacamole.go(REST 토큰) 이식."""
from __future__ import annotations

import base64
import hashlib
import secrets
from abc import ABC, abstractmethod
from datetime import datetime, timezone

import httpx
from sqlalchemy import select

from app.db.database import Database
from app.db.models_guac import (
    GuacConnection,
    GuacConnectionParameter,
    GuacConnectionPermission,
    GuacEntity,
    GuacUser,
)


class GuacamoleError(Exception):
    pass


class GuacamolePasswordHasher:
    """Go 구현과 같은 해시: SHA256(password + HEX_UPPER(salt))."""

    @staticmethod
    def digest(password: str, salt: bytes) -> bytes:
        return hashlib.sha256(password.encode() + salt.hex().upper().encode()).digest()

    @classmethod
    def hash_hex(cls, password: str, salt: bytes) -> str:
        return cls.digest(password, salt).hex()

    @staticmethod
    def random_password(length: int = 12) -> str:
        return base64.urlsafe_b64encode(secrets.token_bytes(length)).decode().rstrip("=")[:length]


class GuacamoleProvisioner(ABC):
    @abstractmethod
    def configure(self, username: str, uuid: str, ip: str, private_key: str) -> str:
        """VM용 Guacamole 사용자·SSH 커넥션을 만들고 접속 비밀번호를 돌려준다 (멱등)."""

    @abstractmethod
    def cleanup(self, uuid: str) -> None: ...


class GuacamoleDbProvisioner(GuacamoleProvisioner):
    def __init__(self, db: Database, hasher: GuacamolePasswordHasher | None = None):
        self._db = db
        self._hasher = hasher or GuacamolePasswordHasher()

    def configure(self, username: str, uuid: str, ip: str, private_key: str) -> str:
        password = self._hasher.random_password(12)
        salt = secrets.token_bytes(32)
        with self._db.session() as s:
            entity = s.scalar(select(GuacEntity).where(GuacEntity.name == uuid, GuacEntity.type == "USER"))
            if entity is None:
                entity = GuacEntity(name=uuid, type="USER")
                s.add(entity)
                s.flush()
            user = s.scalar(select(GuacUser).where(GuacUser.entity_id == entity.entity_id)) \
                or GuacUser(entity_id=entity.entity_id)
            user.password_hash = self._hasher.digest(password, salt)
            user.password_salt = salt
            user.password_date = datetime.now(timezone.utc).replace(tzinfo=None)
            s.add(user)

            name = f"{uuid}-ssh"
            conn = s.scalar(select(GuacConnection).where(GuacConnection.connection_name == name))
            if conn is None:
                conn = GuacConnection(connection_name=name, protocol="ssh")
                s.add(conn)
                s.flush()
            params = {"hostname": ip, "port": "22", "username": username, "private-key": private_key}
            for key, value in params.items():
                row = s.get(GuacConnectionParameter, (conn.connection_id, key)) \
                    or GuacConnectionParameter(connection_id=conn.connection_id, parameter_name=key)
                row.parameter_value = value
                s.add(row)
            if s.get(GuacConnectionPermission, (entity.entity_id, conn.connection_id, "READ")) is None:
                s.add(GuacConnectionPermission(entity_id=entity.entity_id, connection_id=conn.connection_id,
                                               permission="READ"))
            s.commit()
        return password

    def cleanup(self, uuid: str) -> None:
        with self._db.session() as s:
            entity = s.scalar(select(GuacEntity).where(GuacEntity.name == uuid, GuacEntity.type == "USER"))
            conns = s.scalars(select(GuacConnection).where(GuacConnection.connection_name == f"{uuid}-ssh")).all()
            if entity is not None:
                # SQLite 테스트에서도 CASCADE와 같은 결과가 되도록 자식 행을 명시적으로 지운다.
                s.query(GuacConnectionPermission).filter(
                    GuacConnectionPermission.entity_id == entity.entity_id).delete()
                s.query(GuacUser).filter(GuacUser.entity_id == entity.entity_id).delete()
                s.delete(entity)
            for conn in conns:
                still_used = s.scalar(select(GuacConnectionPermission).where(
                    GuacConnectionPermission.connection_id == conn.connection_id).limit(1))
                if still_used is None:
                    s.query(GuacConnectionParameter).filter(
                        GuacConnectionParameter.connection_id == conn.connection_id).delete()
                    s.delete(conn)
            s.commit()


class GuacamoleTokenIssuer(ABC):
    @abstractmethod
    def issue(self, username: str, password: str) -> str: ...


class GuacamoleRestClient(GuacamoleTokenIssuer):
    def __init__(self, base_url: str, timeout: float = 5.0, transport: httpx.BaseTransport | None = None):
        self._client = httpx.Client(base_url=base_url.rstrip("/"), timeout=timeout, transport=transport)

    def issue(self, username: str, password: str) -> str:
        try:
            resp = self._client.post("/api/tokens", data={"username": username, "password": password})
        except httpx.HTTPError as e:
            raise GuacamoleError(f"guacamole unreachable: {e}") from e
        if resp.status_code != 200:
            raise GuacamoleError(f"guacamole auth failed: {resp.status_code}")
        token = resp.json().get("authToken")
        if not token:
            raise GuacamoleError("guacamole returned no authToken")
        return token
