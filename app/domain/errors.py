"""도메인 예외. API 계층이 status_code로 HTTP 응답을 만든다 (detail 문구는 WEB-BE와 호환)."""
from __future__ import annotations


class DomainError(Exception):
    status_code: int = 400

    def __init__(self, detail: str):
        super().__init__(detail)
        self.detail = detail


class InvalidRequestError(DomainError):
    status_code = 400


class AuthenticationError(DomainError):
    status_code = 401


class PermissionDeniedError(DomainError):
    status_code = 403


class NotFoundError(DomainError):
    status_code = 404


class ConflictError(DomainError):
    status_code = 409


class NoCapacityError(ConflictError):
    def __init__(self):
        super().__init__("no capacity")


class JobInProgressError(ConflictError):
    def __init__(self):
        super().__init__("job in progress")


class UpstreamError(DomainError):
    status_code = 502


class NotSupportedError(DomainError):
    status_code = 501


class ServiceUnavailableError(DomainError):
    status_code = 503
