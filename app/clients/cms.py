"""CMS(ovn-go-cms) 클라이언트 — Control client/cms.go 이식."""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass

import httpx


@dataclass(frozen=True)
class CmsAllocation:
    ip: str
    mac_addr: str
    sdn_uuid: str


class CmsError(Exception):
    pass


class CmsGateway(ABC):
    @abstractmethod
    def allocate(self, subnet: str) -> CmsAllocation:
        """subnet 예: "10.0.3." → 그 서브넷의 새 인스턴스 IP·MAC·sdnUUID."""

    @abstractmethod
    def release(self, ip: str) -> None: ...


class CmsClient(CmsGateway):
    PATH = "/New/Instance"

    def __init__(self, host: str, timeout: float = 10.0, transport: httpx.BaseTransport | None = None):
        base = host if host.startswith("http") else f"http://{host}"
        self._client = httpx.Client(base_url=base, timeout=timeout, transport=transport)

    def allocate(self, subnet: str) -> CmsAllocation:
        data = self._request("POST", {"Subnet": subnet})
        try:
            return CmsAllocation(ip=data["IP"], mac_addr=data["macAddr"], sdn_uuid=data["sdnUUID"])
        except (KeyError, TypeError) as e:
            raise CmsError(f"unexpected CMS response: {data}") from e

    def release(self, ip: str) -> None:
        self._request("DELETE", {"IP": ip})

    def _request(self, method: str, body: dict) -> dict:
        try:
            resp = self._client.request(method, self.PATH, json=body, headers={"Accept": "application/json"})
        except httpx.HTTPError as e:
            raise CmsError(f"CMS {method} failed: {e}") from e
        if resp.status_code != 200:
            raise CmsError(f"CMS {method} returned {resp.status_code}: {resp.text[:200]}")
        try:
            return resp.json()
        except ValueError:
            return {}
