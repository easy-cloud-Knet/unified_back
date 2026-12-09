"""api-internal: Core 호스트에서만 접근 (내부망 바인드 + X-Core-Token)."""
from __future__ import annotations

from dataclasses import asdict
from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, Header
from pydantic import BaseModel, ValidationError

from app.api.deps import ContainerDep
from app.domain.errors import InvalidRequestError
from app.services.core_events import HookEvent
from app.services.core_lifecycle import ConnectRequest


def require_core_token(c: ContainerDep, x_core_token: Annotated[str | None, Header()] = None) -> str | None:
    """Core 발급 토큰이면 core_id, 공용 CORE_EVENT_TOKEN 이면 None (07장 3.3)."""
    return c.core_auth.authenticate(x_core_token)


router = APIRouter(dependencies=[Depends(require_core_token)])
join_router = APIRouter()      # 가입 토큰으로 인증 (Core 토큰이 아직 없음)


class ConnectBody(BaseModel):
    machine_id: str
    address: str
    hostname: str | None = None
    vms: list[str] | None = None


class DecommissionBody(BaseModel):
    reason: str | None = None


@join_router.post("/internal/cores/connect", summary="Core 연결 (설치 마지막 단계·부팅 시)")
def connect_core(c: ContainerDep, payload: Annotated[Any, Body()] = None,
                 x_join_token: Annotated[str | None, Header()] = None):
    c.core_lifecycle.check_join_token(x_join_token)          # 본문 검사보다 인증을 먼저
    try:
        body = ConnectBody.model_validate(payload)
    except ValidationError as e:
        raise InvalidRequestError("machine_id and address are required") from e
    r = c.core_lifecycle.connect(x_join_token, ConnectRequest(body.machine_id, body.address, body.hostname, body.vms))
    return asdict(r)


@router.post("/internal/cores/decommission", status_code=202, summary="Core 삭제 요청 (Core 삭제 스크립트)")
def core_decommission(c: ContainerDep, body: DecommissionBody | None = None,
                      x_core_token: Annotated[str | None, Header()] = None):
    core_id = c.core_auth.require_core(x_core_token)
    host = c.core_lifecycle.request_decommission(core_id, "core", body.reason if body else None)
    return {"core_id": host.id, "status": host.status}


class HookEventBody(BaseModel):
    uuid: str
    event: str
    sub: str = ""
    ts: int
    core_id: str | None = None


@router.post("/internal/core-events", summary="libvirt hook 이벤트 (새 형식)")
def core_event(c: ContainerDep, payload: Annotated[Any, Body()] = None):
    try:
        body = HookEventBody.model_validate(payload)
    except ValidationError as e:
        raise InvalidRequestError("Invalid request body") from e
    updated = c.core_events.handle_hook(HookEvent(body.uuid, body.event, body.sub, body.ts, body.core_id))
    return {"result": "updated" if updated else "ignored"}


@router.post("/vm/redis", summary="NEW Core 콜백 (상태 통보 / 작업 실패 통보)")
def core_callback(c: ContainerDep, payload: Annotated[Any, Body()] = None):
    return {"result": c.core_events.handle_callback(payload)}


@join_router.get("/healthz")   # 토큰 없이 (docker healthcheck, 배포 스크립트)
def healthz():
    return {"status": "ok"}
