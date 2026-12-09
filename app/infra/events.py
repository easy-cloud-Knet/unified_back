"""사용자 이벤트 발행 (Redis pub/sub `user:{id}:events`)."""
from __future__ import annotations

import json
from abc import ABC, abstractmethod
from typing import Iterable

from redis import Redis


def user_channel(user_id: str) -> str:
    return f"user:{user_id}:events"


class EventPublisher(ABC):
    @abstractmethod
    def publish(self, user_id: str, event: str, data: dict) -> None: ...

    def publish_many(self, user_ids: Iterable[str], event: str, data: dict) -> None:
        for uid in dict.fromkeys(user_ids):
            self.publish(uid, event, data)


class RedisEventPublisher(EventPublisher):
    def __init__(self, redis: Redis):
        self._redis = redis

    def publish(self, user_id: str, event: str, data: dict) -> None:
        self._redis.publish(user_channel(user_id),
                            json.dumps({"event": event, "data": data}, ensure_ascii=False, default=str))
