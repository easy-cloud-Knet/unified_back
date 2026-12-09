from __future__ import annotations

import secrets
from abc import ABC, abstractmethod
from contextlib import contextmanager
from typing import Iterator

from redis import Redis


class LockNotAcquired(Exception):
    pass


class DistributedLock(ABC):
    @abstractmethod
    def acquire(self, key: str, ttl_seconds: int) -> str | None:
        """성공하면 소유 토큰, 이미 잡혀 있으면 None."""

    @abstractmethod
    def release(self, key: str, token: str) -> None: ...

    @contextmanager
    def hold(self, key: str, ttl_seconds: int) -> Iterator[str]:
        token = self.acquire(key, ttl_seconds)
        if token is None:
            raise LockNotAcquired(key)
        try:
            yield token
        finally:
            self.release(key, token)


class RedisLock(DistributedLock):
    def __init__(self, redis: Redis):
        self._redis = redis

    def acquire(self, key: str, ttl_seconds: int) -> str | None:
        token = secrets.token_hex(8)
        return token if self._redis.set(key, token, nx=True, ex=ttl_seconds) else None

    def release(self, key: str, token: str) -> None:
        # 남의 락을 지우지 않도록 토큰 비교 후 삭제 (WATCH 트랜잭션)
        with self._redis.pipeline() as pipe:
            try:
                pipe.watch(key)
                if pipe.get(key) == token:
                    pipe.multi()
                    pipe.delete(key)
                    pipe.execute()
                else:
                    pipe.unwatch()
            except Exception:  # noqa: BLE001 - 동시 변경이면 이미 남의 락
                pass
