"""/api/jobs, /api/events/stream, /healthz"""
from __future__ import annotations

from fastapi import APIRouter, Request

from app.api.deps import ContainerDep, CookieUser, CurrentUser
from app.api.routers.vms import sse_response

router = APIRouter()


@router.get("/api/jobs/{job_id}", tags=["jobs"], summary="작업 상태 조회")
def get_job(job_id: str, c: ContainerDep, user: CurrentUser):
    return c.vm_queries.job(user, job_id)


@router.get("/api/events/stream", tags=["events"], summary="사용자 이벤트 SSE (쿠키 인증)")
async def events_stream(request: Request, c: ContainerDep, user: CookieUser):
    return sse_response(request, c, user)


@router.get("/healthz", tags=["health"])
def healthz():
    return {"status": "ok"}
