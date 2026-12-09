"""워커 프로세스의 Container (프로세스마다 지연 생성)."""
from __future__ import annotations

from functools import lru_cache

from app.config import Settings
from app.container import Container


@lru_cache(maxsize=1)
def worker_container() -> Container:
    container = Container.from_settings(Settings())
    container.register_cores()
    return container
