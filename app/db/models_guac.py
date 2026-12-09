"""guacamole_db 스키마 중 프로비저닝에 쓰는 테이블 (Control database.md)."""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Integer, LargeBinary, String, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class GuacBase(DeclarativeBase):
    pass


class GuacEntity(GuacBase):
    __tablename__ = "guacamole_entity"
    __table_args__ = (UniqueConstraint("type", "name", name="UK_guacamole_entity_name_scope"),)
    entity_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(128))
    type: Mapped[str] = mapped_column(String(16), default="USER")


class GuacUser(GuacBase):
    __tablename__ = "guacamole_user"
    user_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    entity_id: Mapped[int] = mapped_column(Integer, ForeignKey("guacamole_entity.entity_id", ondelete="CASCADE"),
                                           unique=True)
    password_hash: Mapped[bytes] = mapped_column(LargeBinary(32))
    password_salt: Mapped[bytes | None] = mapped_column(LargeBinary(32))
    password_date: Mapped[datetime] = mapped_column(DateTime)


class GuacConnection(GuacBase):
    __tablename__ = "guacamole_connection"
    connection_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    connection_name: Mapped[str] = mapped_column(String(128))
    protocol: Mapped[str] = mapped_column(String(32))


class GuacConnectionParameter(GuacBase):
    __tablename__ = "guacamole_connection_parameter"
    connection_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("guacamole_connection.connection_id", ondelete="CASCADE"), primary_key=True)
    parameter_name: Mapped[str] = mapped_column(String(128), primary_key=True)
    parameter_value: Mapped[str] = mapped_column(String(4096))


class GuacConnectionPermission(GuacBase):
    __tablename__ = "guacamole_connection_permission"
    entity_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("guacamole_entity.entity_id", ondelete="CASCADE"), primary_key=True)
    connection_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("guacamole_connection.connection_id", ondelete="CASCADE"), primary_key=True)
    permission: Mapped[str] = mapped_column(String(16), primary_key=True, default="READ")
