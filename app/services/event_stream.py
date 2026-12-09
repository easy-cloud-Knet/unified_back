"""SSE: 사용자당 스트림 하나 (`user:{id}:events`). finish_shared_user_feature의 초대 SSE를 확장."""
from __future__ import annotations

import asyncio
import json
import time
from typing import AsyncIterator, Awaitable, Callable

from app.infra.events import user_channel
from app.repositories.uow import UnitOfWorkFactory
from app.services.sharing import InvitationQuery
from app.services.vm_queries import VmQueryService, job_view


class EventSnapshotProvider:
    """연결 직후 보내는 snapshot: 내 VM 목록, 진행 중 작업, 대기 중 초대."""

    def __init__(self, uow_factory: UnitOfWorkFactory, vm_queries: VmQueryService):
        self._uow, self._vm_queries = uow_factory, vm_queries

    def __call__(self, user_id: str) -> dict:
        vms = self._vm_queries.list_for_user(user_id)
        with self._uow() as uow:
            jobs = [job_view(j) for j in uow.jobs.active_for_vms([v["vm_id"] for v in vms])]
            pending = InvitationQuery.pending_requests(uow, user_id)
        return {"vms": vms, "jobs": jobs, "pending_requests": pending}


class EventStreamService:
    RETRY_MS = 3000

    def __init__(self, async_redis, snapshot: Callable[[str], dict], ping_interval: float = 30.0):
        self._redis, self._snapshot, self._ping = async_redis, snapshot, ping_interval

    @classmethod
    def format(cls, event: str, data, *, with_retry: bool = False) -> str:
        body = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False, default=str)
        head = f"retry: {cls.RETRY_MS}\n" if with_retry else ""
        return f"{head}id: {int(time.time() * 1000)}\nevent: {event}\ndata: {body}\n\n"

    async def _next_message(self, pubsub) -> dict | None:
        """ping 간격 안에 도착한 실제 메시지. 구독 확인 같은 제어 메시지는 건너뛰고 남은 시간만큼 더 기다린다."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self._ping
        while (remaining := deadline - loop.time()) > 0:
            message = await pubsub.get_message(ignore_subscribe_messages=True, timeout=remaining)
            if message is not None and message.get("type") == "message":
                return message
        return None

    async def stream(self, user_id: str, is_disconnected: Callable[[], Awaitable[bool]]) -> AsyncIterator[str]:
        pubsub = self._redis.pubsub()
        await pubsub.subscribe(user_channel(user_id))
        try:
            snapshot = await asyncio.to_thread(self._snapshot, user_id)
            yield self.format("snapshot", snapshot, with_retry=True)
            while not await is_disconnected():
                message = await self._next_message(pubsub)
                if message is None:
                    yield self.format("ping", "")
                    continue
                try:
                    payload = json.loads(message["data"])
                    yield self.format(payload.get("event", "message"), payload.get("data", {}))
                except (ValueError, TypeError, AttributeError):
                    continue
        except asyncio.CancelledError:
            pass
        finally:
            await pubsub.unsubscribe(user_channel(user_id))
            await pubsub.aclose()
