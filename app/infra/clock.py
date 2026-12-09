from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime, timezone


class Clock(ABC):
    """시간 의존 로직(만료, 타임스탬프)을 테스트 가능하게 하는 경계. 값은 naive UTC."""

    @abstractmethod
    def now(self) -> datetime: ...

    def timestamp(self) -> int:
        return int(self.now().replace(tzinfo=timezone.utc).timestamp())


class SystemClock(Clock):
    def now(self) -> datetime:
        return datetime.now(timezone.utc).replace(tzinfo=None)
