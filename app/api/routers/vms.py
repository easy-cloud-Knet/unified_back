"""/api/vm — VM 조회·명령·공유·관리자 이전."""
from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel

from app.api.deps import ContainerDep, CookieUser, CurrentUser
from app.domain.enums import PowerAction
from app.domain.errors import InvalidRequestError
from app.services.vm_commands import CreateVmCommand

router = APIRouter()


class CreateVmBody(BaseModel):
    name: str
    os_id: int
    type_id: int
    ip: str | None = None       # 기존 FE 호환 (사용하지 않음)
    amount: int | None = None   # 기존 FE 호환 (사용하지 않음)


class RenameBody(BaseModel):
    new_name: str


class StateBody(BaseModel):
    state: str


def accepted(body: dict) -> JSONResponse:
    return JSONResponse(body, status_code=202)


# ---------------------------------------------------------------- 조회
@router.get("/", summary="VM 생성 옵션 조회")
def options(c: ContainerDep, user: CurrentUser):
    return c.vm_queries.options()


@router.get("/status", summary="내 VM 전체 목록 및 상태")
def list_vms(c: ContainerDep, user: CurrentUser):
    return c.vm_queries.list_for_user(user)


# ---------------------------------------------------------------- 공유 (정적 경로를 동적 경로보다 먼저)
@router.get("/shared-users/invitations", summary="나에게 온 공유 초대 및 관리자 변경 요청 목록")
def invitations(c: ContainerDep, user: CurrentUser):
    return {"pending_requests": c.sharing.pending_requests(user)}


@router.get("/shared-users/invitations/stream", summary="(호환) /api/events/stream 과 같은 SSE")
async def invitations_stream(request: Request, c: ContainerDep, user: CookieUser):
    return sse_response(request, c, user)


# ---------------------------------------------------------------- 명령
@router.post("/", summary="VM 생성 (비동기, 202)")
def create_vm(body: CreateVmBody, c: ContainerDep, user: CurrentUser):
    t = c.vm_commands.request_create(user, CreateVmCommand(body.name, body.os_id, body.type_id))
    return accepted({"msg": "VM creation accepted", "vm_id": t.vm_id, "job_id": t.job_id, "state": t.vm_state.value})


@router.delete("/{vm_id}", summary="VM 삭제 (비동기, 202)")
def delete_vm(vm_id: str, c: ContainerDep, user: CurrentUser):
    t = c.vm_commands.request_delete(user, vm_id)
    return accepted({"msg": "VM deletion accepted", "job_id": t.job_id, "state": t.vm_state.value})


@router.patch("/{vm_id}/name", summary="VM 이름 변경")
def rename_vm(vm_id: str, body: RenameBody, c: ContainerDep, user: CurrentUser):
    name = c.vm_commands.rename(user, vm_id, body.new_name)
    return {"msg": "VM name changed successfully", "vm_id": vm_id, "new_name": name}


@router.patch("/{vm_id}/state", summary="VM 상태 변경 run / stop / terminate (비동기, 202)")
def change_state(vm_id: str, body: StateBody, c: ContainerDep, user: CurrentUser):
    try:
        action = PowerAction(body.state)
    except ValueError as e:
        raise InvalidRequestError("Invalid status") from e
    t = c.vm_commands.request_power(user, vm_id, action)
    return accepted({"msg": f"VM {action.value} accepted", "job_id": t.job_id, "status": "accepted"})


@router.get("/{vm_id}/status", summary="특정 VM 상세 상태")
def vm_detail(vm_id: str, c: ContainerDep, user: CurrentUser):
    return c.vm_queries.detail(user, vm_id)


@router.get("/{vm_id}/connect", summary="VM 접속 URL (Guacamole)")
def connect(vm_id: str, c: ContainerDep, user: CurrentUser):
    return {"url": c.console.connect_url(user, vm_id)}


# ---------------------------------------------------------------- 공유 사용자
@router.post("/{vm_id}/shared-users", summary="공유 사용자 초대")
def invite(vm_id: str, email: str, c: ContainerDep, user: CurrentUser):
    return {"msg": c.sharing.invite(user, vm_id, email)}


@router.patch("/{vm_id}/shared-users/accept", summary="공유 초대 수락")
def accept(vm_id: str, c: ContainerDep, user: CurrentUser):
    c.sharing.accept(user, vm_id)
    return {"msg": "Invitation accepted"}


@router.patch("/{vm_id}/shared-users/reject", summary="공유 초대 거절")
def reject(vm_id: str, c: ContainerDep, user: CurrentUser):
    c.sharing.reject(user, vm_id)
    return {"msg": "Invitation rejected"}


@router.delete("/{vm_id}/shared-users/leave", summary="공유 VM에서 탈퇴")
def leave(vm_id: str, c: ContainerDep, user: CurrentUser):
    c.sharing.leave(user, vm_id)
    return {"msg": "Successfully left the shared VM"}


@router.delete("/{vm_id}/shared-users/{user_email}", summary="공유 사용자 제거 (owner)")
def remove_shared(vm_id: str, user_email: str, c: ContainerDep, user: CurrentUser):
    c.sharing.remove(user, vm_id, user_email)
    return {"msg": "Shared user removed"}


@router.get("/{vm_id}/shared-users", summary="공유 사용자 목록")
def shared_users(vm_id: str, c: ContainerDep, user: CurrentUser):
    return c.sharing.list_shared(user, vm_id)


# ---------------------------------------------------------------- 관리자 이전
@router.post("/{vm_id}/admin/change-request", summary="관리자 변경 요청 (이메일 발송)")
def request_admin_change(vm_id: str, new_admin_email: str, c: ContainerDep, user: CurrentUser):
    email = c.admin_transfer.request(user, vm_id, new_admin_email)
    return {"msg": f"Verification email sent to {email}"}


@router.post("/{vm_id}/admin/verify", summary="관리자 변경 코드 검증 및 확정")
def verify_admin_change(vm_id: str, code: str, c: ContainerDep, user: CurrentUser):
    c.admin_transfer.verify(user, vm_id, code)
    return {"msg": "Admin changed successfully"}


@router.patch("/{vm_id}/admin/reject", summary="관리자 변경 거절")
def reject_admin_change(vm_id: str, c: ContainerDep, user: CurrentUser):
    c.admin_transfer.reject(user, vm_id)
    return {"msg": "Admin change request rejected"}


@router.get("/{vm_id}/admin/change-request", summary="관리자 변경 요청 조회")
def get_admin_change(vm_id: str, c: ContainerDep, user: CurrentUser):
    return c.admin_transfer.latest(user, vm_id)


# ---------------------------------------------------------------- SSE 공통
def sse_response(request: Request, c, user: str) -> StreamingResponse:
    return StreamingResponse(
        c.event_stream.stream(user, request.is_disconnected),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "Connection": "keep-alive"},
    )
