"""Unit of Work: web_backend + core_base 세션을 묶고 저장소를 노출한다."""
from __future__ import annotations

from app.db.database import Database
from app.repositories.catalog import CatalogRepository, InstanceRepository, SubnetRepository
from app.repositories.jobs import CoreHostRepository, JobRepository
from app.repositories.users import UserRepository, VerificationCodeRepository
from app.repositories.vms import AdminChangeRepository, SharedUserRepository, VmRepository


class UnitOfWork:
    def __init__(self, web_db: Database, core_db: Database):
        self._web_db, self._core_db = web_db, core_db

    def __enter__(self) -> "UnitOfWork":
        self.web = self._web_db.session()
        self.core = self._core_db.session()
        self.users = UserRepository(self.web)
        self.codes = VerificationCodeRepository(self.web)
        self.vms = VmRepository(self.web)
        self.shares = SharedUserRepository(self.web)
        self.admin_changes = AdminChangeRepository(self.web)
        self.jobs = JobRepository(self.web)
        self.cores = CoreHostRepository(self.web)
        self.catalog = CatalogRepository(self.core)
        self.instances = InstanceRepository(self.core)
        self.subnets = SubnetRepository(self.core)
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        try:
            if exc_type is not None:
                self.rollback()
        finally:
            self.web.close()
            self.core.close()

    def commit(self) -> None:
        self.web.commit()
        self.core.commit()

    def rollback(self) -> None:
        self.web.rollback()
        self.core.rollback()


class UnitOfWorkFactory:
    def __init__(self, web_db: Database, core_db: Database):
        self._web_db, self._core_db = web_db, core_db

    def __call__(self) -> UnitOfWork:
        return UnitOfWork(self._web_db, self._core_db)
