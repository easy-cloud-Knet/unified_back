"""관리자 API (07-core-lifecycle.md 5·6장). 관리자 GUI 페이지가 사용한다."""
from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from app.api.deps import ContainerDep, CurrentUser


def admin_user(c: ContainerDep, user: CurrentUser) -> str:
    return c.admins.require_admin(user)


AdminUser = Annotated[str, Depends(admin_user)]

router = APIRouter(prefix="/api/admin", tags=["admin"])


class DecommissionBody(BaseModel):
    reason: str | None = None


class DecisionBody(BaseModel):
    action: str = ""


@router.get("/cores", summary="Core 목록 (상태·용량·VM 수)")
def list_cores(c: ContainerDep, admin: AdminUser):
    return c.core_admin.list_cores()


@router.get("/cores/join-info", summary="Core 설치 때 입력할 접속 URL과 가입 토큰")
def join_info(c: ContainerDep, admin: AdminUser):
    return c.core_admin.join_info()


@router.post("/cores/{core_id}/decommission", status_code=202, summary="Core 삭제 요청 (관리자)")
def request_decommission(core_id: str, body: DecommissionBody, c: ContainerDep, admin: AdminUser):
    host = c.core_lifecycle.request_decommission(core_id, admin, body.reason)
    return {"core_id": host.id, "status": host.status}


@router.post("/cores/{core_id}/decommission/decision", status_code=202,
             summary="Core 삭제 시 VM 처리 결정 (delete_vms | migrate)")
def decide(core_id: str, body: DecisionBody, c: ContainerDep, admin: AdminUser):
    r = c.core_lifecycle.decide(core_id, admin, body.action)
    return JSONResponse({"core_id": r.core_id, "action": r.action, "deleting": r.deleting, "skipped": r.skipped},
                        status_code=202)


@router.delete("/cores/{core_id}/decommission", summary="Core 삭제 요청 취소")
def cancel_decommission(core_id: str, c: ContainerDep, admin: AdminUser):
    return {"core_id": core_id, "status": c.core_lifecycle.cancel_decommission(core_id)}
