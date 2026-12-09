"""KWS_Core HTTP 클라이언트 — NEW Core-Back API 명세.

Core 규약: GET도 JSON 바디로 파라미터를 받는다. 응답 봉투는 `{information?, message, errors?, errorDebug?}`.
"""
from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from typing import Any, Callable

import httpx

log = logging.getLogger(__name__)


# ---------------------------------------------------------------- 에러 계층
class CoreError(Exception):
    """Core 호출 실패의 기반 클래스."""

    transient: bool = False


class CoreUnavailableError(CoreError):
    """연결 실패·타임아웃·응답 없이 끊김 (Core 미들웨어 패닉 포함). 결과를 알 수 없음."""
    transient = True


class CoreHttpError(CoreError):
    def __init__(self, status: int, error_type: str = "", debug: str = ""):
        super().__init__(f"Core {status} {error_type}: {debug}".strip())
        self.status, self.error_type, self.debug = status, error_type, debug

    def describe(self) -> str:
        return f"{self.status} {self.error_type}".strip() + (f" ({self.debug})" if self.debug else "")


class CoreBadRequestError(CoreHttpError):
    """400: 바디 디코딩 실패. 재시도해도 같으므로 영구 오류."""


class CoreConflictError(CoreHttpError):
    """409: 같은 UUID가 이미 있음."""


class CoreOperationError(CoreHttpError):
    """5xx: 작업 실패. 작업별로 해석한다."""
    transient = True


class CoreNotFoundError(CoreOperationError):
    """5xx + `Domain Not Found`."""
    transient = False


# ---------------------------------------------------------------- 인터페이스
class CoreGateway(ABC):
    @abstractmethod
    def create_vm(self, payload: dict) -> dict: ...

    @abstractmethod
    def boot_vm(self, uuid: str) -> dict: ...

    @abstractmethod
    def force_shutdown_vm(self, uuid: str) -> dict: ...

    @abstractmethod
    def delete_vm(self, uuid: str, delete_type: int = 0) -> dict: ...

    @abstractmethod
    def status_vm(self, uuid: str, data_type: int = 0) -> dict: ...

    @abstractmethod
    def status_host(self, data_type: int) -> dict: ...

    @abstractmethod
    def vm_all_info(self) -> Any: ...

    @abstractmethod
    def all_uuids(self) -> list[str]: ...

    @abstractmethod
    def all_uuid_status_list(self) -> dict[str, int]:
        """{uuid: libvirt 상태 정수}"""

    @abstractmethod
    def metrics(self) -> str: ...

    # 공통 해석 도우미 ------------------------------------------------------
    def current_state(self, uuid: str) -> int | None:
        """statusVM dataType 0 의 currentState. 도메인이 없으면 None."""
        try:
            info = self.status_vm(uuid, 0) or {}
        except CoreNotFoundError:
            return None
        state = info.get("currentState", info.get("state"))
        return int(state) if state is not None else None

    def domain_exists(self, uuid: str) -> bool:
        return uuid in self.all_uuid_status_list()


class CoreGatewayFactory(ABC):
    @abstractmethod
    def for_core(self, core_id: str, read_timeout: float | None = None) -> CoreGateway: ...

    @abstractmethod
    def for_address(self, address: str, read_timeout: float | None = None) -> CoreGateway:
        """아직 core_id 가 없는 Core (connect 중) 에 접근할 때."""


# ---------------------------------------------------------------- 구현
class CoreClient(CoreGateway):
    STATE_NAMES = {"nostate": 0, "running": 1, "blocked": 2, "paused": 3, "shutdown": 4, "shutoff": 5,
                   "crashed": 6, "pmsuspended": 7}

    def __init__(self, address: str, *, connect_timeout: float = 3.0, read_timeout: float = 30.0,
                 transport: httpx.BaseTransport | None = None):
        base = address if address.startswith("http") else f"http://{address}"
        self._client = httpx.Client(base_url=base, transport=transport,
                                    timeout=httpx.Timeout(read_timeout, connect=connect_timeout))

    # --- VM 생명주기 ---
    def create_vm(self, payload: dict) -> dict:
        return self._call("POST", "/createVM", payload)

    def boot_vm(self, uuid: str) -> dict:
        return self._call("POST", "/bootVM", {"uuid": uuid})

    def force_shutdown_vm(self, uuid: str) -> dict:
        return self._call("POST", "/forceShutDownVM", {"uuid": uuid})

    def delete_vm(self, uuid: str, delete_type: int = 0) -> dict:
        return self._call("POST", "/deleteVM", {"uuid": uuid, "deleteType": delete_type})

    # --- 상태 ---
    def status_vm(self, uuid: str, data_type: int = 0) -> dict:
        return self._call("GET", "/statusVM", {"uuid": uuid, "dataType": data_type}).get("information") or {}

    def status_host(self, data_type: int) -> dict:
        return self._call("GET", "/statusHost", {"host_dataType": data_type}).get("information") or {}

    def vm_all_info(self) -> Any:
        return self._call("GET", "/vmAllInfo").get("information")

    def all_uuids(self) -> list[str]:
        info = self._call("GET", "/allUUIDs").get("information") or []
        return [str(u) for u in info]

    def all_uuid_status_list(self) -> dict[str, int]:
        return self._parse_status_list(self._call("GET", "/allUUIDStatusList").get("information"))

    def metrics(self) -> str:
        try:
            resp = self._client.get("/metrics")
        except httpx.HTTPError as e:
            raise CoreUnavailableError(str(e)) from e
        return resp.text

    # --- 내부 ---
    def _call(self, method: str, path: str, body: dict | None = None) -> dict:
        try:
            resp = self._client.request(method, path, json=body) if body is not None \
                else self._client.request(method, path)
        except (httpx.TimeoutException, httpx.TransportError) as e:
            raise CoreUnavailableError(f"{method} {path}: {e}") from e
        data = self._json(resp)
        if resp.status_code >= 400:
            raise self._to_error(resp.status_code, data)
        return data if isinstance(data, dict) else {"information": data}

    @staticmethod
    def _json(resp: httpx.Response) -> Any:
        try:
            return resp.json()
        except ValueError:
            return {"message": resp.text}

    @staticmethod
    def _to_error(status: int, data: Any) -> CoreHttpError:
        data = data if isinstance(data, dict) else {}
        errors = data.get("errors") or {}
        error_type = str(errors.get("error type") or errors.get("errorType") or "")
        debug = str(data.get("errorDebug") or data.get("message") or "")
        if status == 400:
            return CoreBadRequestError(status, error_type, debug)
        if status == 409:
            return CoreConflictError(status, error_type, debug)
        if error_type == "Domain Not Found" or status == 404:
            return CoreNotFoundError(status, error_type, debug)
        return CoreOperationError(status, error_type, debug)

    @classmethod
    def _state_value(cls, raw: Any) -> int | None:
        if isinstance(raw, dict):
            for key in ("currentState", "state", "State", "status", "Status"):
                if key in raw:
                    return cls._state_value(raw[key])
            return None
        if isinstance(raw, bool):
            return None
        if isinstance(raw, int):
            return raw
        if isinstance(raw, str):
            return int(raw) if raw.isdigit() else cls.STATE_NAMES.get(raw.lower())
        return None

    @classmethod
    def _parse_status_list(cls, information: Any) -> dict[str, int]:
        """응답 형식이 명세에 없어 관대하게 파싱한다: 리스트[{UUID, currentState}] 또는 {uuid: state}."""
        result: dict[str, int] = {}
        if isinstance(information, dict):
            for uuid, raw in information.items():
                state = cls._state_value(raw)
                if state is not None:
                    result[str(uuid)] = state
        elif isinstance(information, list):
            for item in information:
                if not isinstance(item, dict):
                    continue
                uuid = item.get("UUID") or item.get("uuid") or item.get("Uuid")
                state = cls._state_value(item)
                if uuid and state is not None:
                    result[str(uuid)] = state
        return result


class CoreClientFactory(CoreGatewayFactory):
    """core_id → CoreClient. 주소는 DB(core_hosts.address)에서 찾는다 (Core가 런타임에 연결되므로).

    작업마다 읽기 타임아웃이 달라 호출 측에서 지정할 수 있다.
    """

    def __init__(self, address_of: Callable[[str], str | None], connect_timeout: float = 3.0,
                 read_timeout: float = 30.0):
        self._address_of = address_of
        self._connect, self._read = connect_timeout, read_timeout

    def for_core(self, core_id: str, read_timeout: float | None = None) -> CoreGateway:
        address = self._address_of(core_id)
        if not address:
            raise KeyError(f"unknown core: {core_id}")
        return self.for_address(address, read_timeout)

    def for_address(self, address: str, read_timeout: float | None = None) -> CoreGateway:
        return CoreClient(address, connect_timeout=self._connect, read_timeout=read_timeout or self._read)
