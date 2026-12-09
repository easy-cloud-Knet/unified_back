"""FastAPI 의존성: Container 조회와 인증."""
from __future__ import annotations

from typing import Annotated

from fastapi import Cookie, Depends, Request
from fastapi.security import OAuth2PasswordBearer

from app.container import Container
from app.domain.errors import AuthenticationError

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/users/token", auto_error=False)


def get_container(request: Request) -> Container:
    return request.app.state.container


ContainerDep = Annotated[Container, Depends(get_container)]


def current_user(container: ContainerDep, token: Annotated[str | None, Depends(oauth2_scheme)]) -> str:
    if not token:
        raise AuthenticationError("Not authenticated")
    return container.auth.user_from_access_token(token)


def current_user_from_cookie(container: ContainerDep, accessToken: Annotated[str | None, Cookie()] = None) -> str:
    if not accessToken:
        raise AuthenticationError("Not authenticated")
    return container.auth.user_from_access_token(accessToken)


CurrentUser = Annotated[str, Depends(current_user)]
CookieUser = Annotated[str, Depends(current_user_from_cookie)]
