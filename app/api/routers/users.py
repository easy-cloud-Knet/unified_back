"""/api/users — WEB-BE와 같은 계약."""
from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends
from fastapi.security import OAuth2PasswordRequestForm
from pydantic import BaseModel

from app.api.deps import ContainerDep, CurrentUser
from app.domain.errors import InvalidRequestError

router = APIRouter()


class EmailBody(BaseModel):
    email: str


class LoginBody(EmailBody):
    password: str


class RegisterBody(BaseModel):
    username: str
    email: str
    password: str


class EmailCodeBody(EmailBody):
    code: str


class NewPasswordBody(EmailCodeBody):
    new_password: str


@router.post("/token", summary="Swagger UI 전용 OAuth2 토큰 발급 (username에 이메일)")
def token_for_swagger(c: ContainerDep, form: Annotated[OAuth2PasswordRequestForm, Depends()]):
    return {"access_token": c.auth.token_for_form(form.username, form.password), "token_type": "bearer"}


@router.post("/login")
def login(body: LoginBody, c: ContainerDep):
    r = c.auth.login(body.email, body.password)
    return {"access_token": r.access_token, "refresh_token": r.refresh_token, "token_type": "bearer",
            "user": {"id": r.user_id, "username": r.username, "email": r.email}}


@router.post("/register")
def register(body: RegisterBody, c: ContainerDep):
    user_id = c.accounts.register(body.username, body.email, body.password)
    return {"msg": "User registered successfully", "id": user_id}


@router.post("/send-email")
def send_email(body: EmailBody, c: ContainerDep):
    c.verification.send_code(body.email)
    return {"msg": f"Verification email sent for {body.email}"}


@router.post("/verify-code")
def verify_code(body: EmailCodeBody, c: ContainerDep):
    if not c.verification.verify(body.email, body.code):
        raise InvalidRequestError("Invalid verification code")
    return {"msg": "Verification successful"}


@router.post("/change-password")
def change_password(body: NewPasswordBody, c: ContainerDep, user: CurrentUser):
    c.accounts.change_password(user, body.email, body.code, body.new_password)
    return {"msg": "Password changed successfully"}


@router.post("/reset-password")
def reset_password(body: NewPasswordBody, c: ContainerDep):
    c.accounts.reset_password(body.email, body.code, body.new_password)
    return {"msg": "Password reset successfully"}


@router.post("/refresh-access-token")
def refresh_access_token(refresh_token: str, c: ContainerDep):
    return {"access_token": c.auth.refresh_access(refresh_token), "token_type": "bearer"}


@router.post("/refresh-token")
def refresh_refresh_token(refresh_token: str, c: ContainerDep):
    return {"refresh_token": c.auth.refresh_refresh(refresh_token), "token_type": "bearer"}


@router.get("/me", summary="내 정보 (관리자 여부 포함)")
def me(c: ContainerDep, user: CurrentUser):
    profile = c.accounts.profile(user)
    return {**profile, "is_admin": c.admins.is_admin(user)}
