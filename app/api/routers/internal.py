"""api-internal: Core 호스트에서만 접근 (내부망 바인드 + X-Core-Token)."""
from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, Header
from pydantic import BaseModel, ValidationError

from app.api.deps import ContainerDep
from app.domain.errors import AuthenticationError, InvalidRequestError
from app.services.core_events import HookEvent


def require_core_token(c: ContainerDep, x_core_token: Annotated[str | None, Header()] = None) -> None:
    expected = c.settings.core_event_token
    if expected and x_core_token != expected:
        raise AuthenticationError("invalid core token")


router = APIRouter(dependencies=[Depends(require_core_token)])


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


@router.get("/healthz")
def healthz():
    return {"status": "ok"}
