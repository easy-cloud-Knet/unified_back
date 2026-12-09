from __future__ import annotations

from sqlalchemy.orm import Session


class Repository:
    """세션 하나를 감싸는 저장소 기반 클래스. 트랜잭션 경계는 UnitOfWork가 정한다."""

    def __init__(self, session: Session):
        self._s = session

    def add(self, entity) -> None:
        self._s.add(entity)

    def delete(self, entity) -> None:
        self._s.delete(entity)

    def flush(self) -> None:
        self._s.flush()
