"""core_base 스키마 (기존 KWS_Control 테이블 그대로)."""
from __future__ import annotations

from sqlalchemy import Integer, String
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class CoreBase(DeclarativeBase):
    pass


class InstanceType(CoreBase):
    __tablename__ = "InstanceType"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    typename: Mapped[str] = mapped_column(String(64))
    vcpu: Mapped[int] = mapped_column(Integer)
    ram: Mapped[int] = mapped_column(Integer)    # GiB
    disk: Mapped[int] = mapped_column(Integer)   # GiB


class OsImage(CoreBase):
    __tablename__ = "os"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(128))


class InstInfo(CoreBase):
    __tablename__ = "inst_info"
    uuid: Mapped[str] = mapped_column(String(128), primary_key=True)
    inst_ip: Mapped[str | None] = mapped_column(String(64))
    guac_pass: Mapped[str | None] = mapped_column(String(256))
    inst_mem: Mapped[int | None] = mapped_column(Integer)
    inst_vcpu: Mapped[int | None] = mapped_column(Integer)
    inst_disk: Mapped[int | None] = mapped_column(Integer)


class InstLoc(CoreBase):
    __tablename__ = "inst_loc"
    uuid: Mapped[str] = mapped_column(String(128), primary_key=True)
    core: Mapped[int] = mapped_column(Integer)


class SubnetRow(CoreBase):
    __tablename__ = "subnet"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    last_subnet: Mapped[str] = mapped_column(String(64))
