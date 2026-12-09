"""DB 엔진·세션 래퍼. 스키마(web_backend / core_base / guacamole_db)마다 인스턴스 하나."""
from __future__ import annotations

from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker
from sqlalchemy.pool import StaticPool


class Database:
    def __init__(self, engine: Engine):
        self._engine = engine
        self._sessionmaker = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

    @classmethod
    def from_url(cls, url: str, echo: bool = False) -> "Database":
        kwargs: dict = {"echo": echo, "pool_pre_ping": True}
        if url.startswith("sqlite"):
            kwargs["connect_args"] = {"check_same_thread": False}
        else:
            kwargs.update(pool_recycle=1800, pool_timeout=30)
        return cls(create_engine(url, **kwargs))

    @classmethod
    def in_memory(cls) -> "Database":
        """테스트용: 연결 하나를 공유하는 SQLite 메모리 DB."""
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        return cls(engine)

    @property
    def engine(self) -> Engine:
        return self._engine

    def session(self) -> Session:
        return self._sessionmaker()

    def create_all(self, base: type[DeclarativeBase]) -> None:
        base.metadata.create_all(self._engine)
