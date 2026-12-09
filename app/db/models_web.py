"""web_backend 스키마. 기존 WEB-BE 테이블 + 신규 vm_jobs, core_hosts."""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import JSON, Boolean, DateTime, ForeignKey, Integer, String, func
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class WebBase(DeclarativeBase):
    pass


class User(WebBase):
    __tablename__ = "users"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    username: Mapped[str] = mapped_column(String(50), unique=True)
    email: Mapped[str] = mapped_column(String(100), unique=True)
    password: Mapped[str] = mapped_column(String(255))
    created_at: Mapped[datetime | None] = mapped_column(DateTime, server_default=func.now())


class VirtualMachine(WebBase):
    __tablename__ = "virtual_machines"
    vm_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    owner_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id", ondelete="CASCADE"))
    vm_name: Mapped[str] = mapped_column(String(100))
    is_public: Mapped[bool] = mapped_column(Boolean, default=False)
    instance_type: Mapped[int] = mapped_column(Integer)
    os: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime | None] = mapped_column(DateTime, server_default=func.now())
    # --- 신규 컬럼 (sql/001_unified_backend.sql) ---
    state: Mapped[str] = mapped_column(String(16), default="running")
    current_job_id: Mapped[str | None] = mapped_column(String(26), nullable=True)
    error: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    core_id: Mapped[str | None] = mapped_column(String(32), nullable=True)


class VmSharedUser(WebBase):
    __tablename__ = "vm_shared_users"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    vm_id: Mapped[str] = mapped_column(String(36), ForeignKey("virtual_machines.vm_id", ondelete="CASCADE"))
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id", ondelete="CASCADE"))
    created_at: Mapped[datetime | None] = mapped_column(DateTime, server_default=func.now())
    status: Mapped[str] = mapped_column(String(16), default="pending")


class VerificationCode(WebBase):
    __tablename__ = "verification_codes"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    email: Mapped[str] = mapped_column(String(255), unique=True)
    code: Mapped[str] = mapped_column(String(6))
    expires_at: Mapped[datetime] = mapped_column(DateTime)
    created_at: Mapped[datetime | None] = mapped_column(DateTime, server_default=func.now())


class VmAdminChangeRequest(WebBase):
    __tablename__ = "vm_admin_change_requests"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    vm_id: Mapped[str] = mapped_column(String(36), ForeignKey("virtual_machines.vm_id", ondelete="CASCADE"))
    old_admin_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id", ondelete="CASCADE"))
    new_admin_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id", ondelete="CASCADE"))
    status: Mapped[str] = mapped_column(String(16), default="pending")
    created_at: Mapped[datetime | None] = mapped_column(DateTime, server_default=func.now())


class VmJob(WebBase):
    """Celery 작업의 진실 원천 (result backend 대신)."""
    __tablename__ = "vm_jobs"
    id: Mapped[str] = mapped_column(String(26), primary_key=True)
    vm_uuid: Mapped[str] = mapped_column(String(36), index=True)
    op: Mapped[str] = mapped_column(String(16))
    state: Mapped[str] = mapped_column(String(16), default="queued", index=True)
    step: Mapped[str | None] = mapped_column(String(32), nullable=True)
    checkpoint: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    core_id: Mapped[str] = mapped_column(String(32))
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    enqueue_count: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    requested_by: Mapped[str] = mapped_column(String(36))
    created_at: Mapped[datetime] = mapped_column(DateTime)
    updated_at: Mapped[datetime] = mapped_column(DateTime)


class CoreHost(WebBase):
    """Core별 용량과 예약량. 행 잠금으로 예약한다 (Control 인메모리 자원표 대체)."""
    __tablename__ = "core_hosts"
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    idx: Mapped[int] = mapped_column(Integer, unique=True)          # inst_loc.core 와 대응
    address: Mapped[str] = mapped_column(String(64))
    is_alive: Mapped[bool] = mapped_column(Boolean, default=False)
    fail_count: Mapped[int] = mapped_column(Integer, default=0)
    total_vcpu: Mapped[int | None] = mapped_column(Integer, nullable=True)
    total_mem_gib: Mapped[int | None] = mapped_column(Integer, nullable=True)
    total_disk_gib: Mapped[int | None] = mapped_column(Integer, nullable=True)
    reserved_vcpu: Mapped[int] = mapped_column(Integer, default=0)
    reserved_mem_gib: Mapped[int] = mapped_column(Integer, default=0)
    reserved_disk_gib: Mapped[int] = mapped_column(Integer, default=0)
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # --- Core 수명주기 (sql/002_core_lifecycle.sql) ---
    status: Mapped[str] = mapped_column(String(16), default="active")
    machine_id: Mapped[str | None] = mapped_column(String(64), unique=True, nullable=True)
    hostname: Mapped[str | None] = mapped_column(String(255), nullable=True)
    token_hash: Mapped[str | None] = mapped_column(String(64), index=True, nullable=True)
    connected_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    disconnected_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    decommission_requested_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    decommission_requested_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    decommission_reason: Mapped[str | None] = mapped_column(String(255), nullable=True)
