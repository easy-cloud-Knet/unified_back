"""Redis db0 의 VM 런타임 상태 키 `{uuid}` (기존 Control 형식 유지) + 사용자 VM 목록 캐시."""
from __future__ import annotations

import json
from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass

from redis import Redis
from redis.exceptions import WatchError


@dataclass
class VmRuntimeState:
    uuid: str
    status: str = "unknown"
    time: int = 0
    ip: str | None = None
    cpu: int | None = None
    memory: int | None = None
    disk: int | None = None

    @classmethod
    def from_json(cls, raw: str) -> "VmRuntimeState":
        d = json.loads(raw)
        return cls(uuid=d.get("uuid", ""), status=d.get("status") or "unknown", time=int(d.get("time") or 0),
                   ip=d.get("ip"), cpu=d.get("cpu"), memory=d.get("memory"), disk=d.get("disk"))

    def to_json(self) -> str:
        return json.dumps(asdict(self))


class VmStateStore(ABC):
    @abstractmethod
    def get(self, uuid: str) -> VmRuntimeState | None: ...

    @abstractmethod
    def get_many(self, uuids: list[str]) -> list[VmRuntimeState | None]: ...

    @abstractmethod
    def put(self, state: VmRuntimeState) -> None: ...

    @abstractmethod
    def apply_status(self, uuid: str, status: str, ts: int) -> bool:
        """ts가 저장된 time보다 클 때만 status/time을 바꾼다. 키가 없으면 만든다. 바뀌면 True."""

    @abstractmethod
    def delete(self, uuid: str) -> None: ...


class RedisVmStateStore(VmStateStore):
    def __init__(self, redis: Redis):
        self._redis = redis

    def get(self, uuid: str) -> VmRuntimeState | None:
        raw = self._redis.get(uuid)
        return self._parse(raw)

    def get_many(self, uuids: list[str]) -> list[VmRuntimeState | None]:
        return [self._parse(raw) for raw in self._redis.mget(uuids)] if uuids else []

    def put(self, state: VmRuntimeState) -> None:
        self._redis.set(state.uuid, state.to_json())

    def apply_status(self, uuid: str, status: str, ts: int) -> bool:
        with self._redis.pipeline() as pipe:
            for _ in range(5):
                try:
                    pipe.watch(uuid)
                    current = self._parse(pipe.get(uuid)) or VmRuntimeState(uuid=uuid)
                    if current.time and ts <= current.time:
                        pipe.unwatch()
                        return False
                    current.status, current.time = status, ts
                    pipe.multi()
                    pipe.set(uuid, current.to_json())
                    pipe.execute()
                    return True
                except WatchError:
                    continue
        return False

    def delete(self, uuid: str) -> None:
        self._redis.delete(uuid)

    @staticmethod
    def _parse(raw) -> VmRuntimeState | None:
        if not raw:
            return None
        try:
            return VmRuntimeState.from_json(raw)
        except (ValueError, TypeError):
            return None


class VmListCache:
    """`user:{id}:vms` 30초 캐시."""

    TTL = 30

    def __init__(self, redis: Redis):
        self._redis = redis

    @staticmethod
    def key(user_id: str) -> str:
        return f"user:{user_id}:vms"

    def get(self, user_id: str) -> list[dict] | None:
        raw = self._redis.get(self.key(user_id))
        return json.loads(raw) if raw else None

    def set(self, user_id: str, rows: list[dict]) -> None:
        self._redis.setex(self.key(user_id), self.TTL, json.dumps(rows, default=str))

    def invalidate(self, user_ids) -> None:
        keys = [self.key(u) for u in user_ids]
        if keys:
            self._redis.delete(*keys)
