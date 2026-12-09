"""객체 그래프 조립 지점 (Composition Root).

api·api-internal·worker·beat가 모두 이 클래스로 같은 서비스를 얻는다.
테스트는 생성자에 테스트 더블을 넣어 외부 시스템을 바꿔 끼운다.
"""
from __future__ import annotations

from datetime import timedelta
from functools import cached_property

from redis import Redis

from app.clients.cms import CmsClient, CmsGateway
from app.clients.core import CoreClientFactory, CoreGatewayFactory
from app.clients.guacamole import (
    GuacamoleDbProvisioner,
    GuacamoleProvisioner,
    GuacamoleRestClient,
    GuacamoleTokenIssuer,
)
from app.config import Settings
from app.db.database import Database
from app.infra.clock import Clock, SystemClock
from app.infra.email import EmailSender, SmtpEmailSender
from app.infra.events import EventPublisher, RedisEventPublisher
from app.infra.ids import IdFactory
from app.infra.lock import RedisLock
from app.infra.ssh_keys import RsaSshKeyGenerator, SshKeyGenerator
from app.infra.vm_state import RedisVmStateStore, VmListCache
from app.repositories.uow import UnitOfWorkFactory
from app.services.accounts import AccountService, AuthService, VerificationService
from app.services.admin import AdminDirectory, AdminNotifier
from app.services.admin_transfer import AdminTransferService
from app.services.allocator import ResourceAllocator
from app.services.console import ConsoleService
from app.services.core_events import CoreEventService
from app.services.core_lifecycle import CoreAdminService, CoreLifecycleService, CoreTokenAuthenticator
from app.services.event_stream import EventSnapshotProvider, EventStreamService
from app.services.security import BcryptPasswordHasher, TokenService
from app.services.sharing import SharingService
from app.services.subnet import SubnetAllocator
from app.services.vm_commands import VmCommandService
from app.services.vm_queries import VmQueryService
from app.workers.dispatcher import CeleryJobDispatcher, JobDispatcher
from app.workers.handlers.base import WorkerDeps
from app.workers.handlers.finalizer import JobFinalizer
from app.workers.handlers.maintenance import CoreSyncService, JobReaper
from app.workers.handlers.vm_create import VmCreateCompensator, VmCreateSaga, VmUserTemplate
from app.workers.handlers.vm_delete import VmDeleteHandler
from app.workers.handlers.vm_power import VmPowerHandler
from app.workers.queues import CeleryCoreQueueRegistry, CoreQueueRegistry


class Container:
    def __init__(
        self,
        settings: Settings,
        *,
        web_db: Database,
        core_db: Database,
        guac_db: Database | None = None,
        redis: Redis,
        async_redis=None,
        core_factory: CoreGatewayFactory | None = None,
        cms: CmsGateway | None = None,
        guac_provisioner: GuacamoleProvisioner | None = None,
        guac_tokens: GuacamoleTokenIssuer | None = None,
        publisher: EventPublisher | None = None,
        dispatcher: JobDispatcher | None = None,
        email_sender: EmailSender | None = None,
        keygen: SshKeyGenerator | None = None,
        queue_registry: CoreQueueRegistry | None = None,
        clock: Clock | None = None,
        ids: IdFactory | None = None,
    ):
        self.settings = settings
        self.web_db, self.core_db, self.guac_db = web_db, core_db, guac_db
        self.redis, self._async_redis = redis, async_redis
        self.clock = clock or SystemClock()
        self.ids = ids or IdFactory()
        self.core_factory = core_factory or CoreClientFactory(self._core_address, settings.core_connect_timeout)
        self.cms = cms or CmsClient(settings.cms_host, settings.cms_timeout)
        self.guac_provisioner = guac_provisioner or GuacamoleDbProvisioner(guac_db)
        self.guac_tokens = guac_tokens or GuacamoleRestClient(settings.guac_base_url, settings.guac_timeout)
        self.publisher = publisher or RedisEventPublisher(redis)
        self._dispatcher = dispatcher
        self.email_sender = email_sender or SmtpEmailSender(settings.smtp_server, settings.smtp_port,
                                                            settings.sender_email, settings.sender_password)
        self.keygen = keygen or RsaSshKeyGenerator()
        self._queue_registry = queue_registry

    @classmethod
    def from_settings(cls, settings: Settings) -> "Container":
        from redis import asyncio as aioredis
        return cls(
            settings,
            web_db=Database.from_url(settings.database_backend, settings.db_echo),
            core_db=Database.from_url(settings.database_core_base, settings.db_echo),
            guac_db=Database.from_url(settings.database_guacamole, settings.db_echo),
            redis=Redis.from_url(settings.redis_url, decode_responses=True),
            async_redis=aioredis.Redis.from_url(settings.redis_url, decode_responses=True),
        )

    # ------------------------------------------------------------ 인프라
    @cached_property
    def dispatcher(self) -> JobDispatcher:
        if self._dispatcher is not None:
            return self._dispatcher
        from app.workers.celery_app import celery_app
        return CeleryJobDispatcher(celery_app)

    @cached_property
    def queue_registry(self) -> CoreQueueRegistry:
        if self._queue_registry is not None:
            return self._queue_registry
        from app.workers.celery_app import celery_app
        return CeleryCoreQueueRegistry(celery_app)

    def _core_address(self, core_id: str) -> str | None:
        with self.uow_factory() as uow:
            host = uow.cores.get(core_id)
            return host.address if host else None

    @cached_property
    def async_redis(self):
        if self._async_redis is None:
            from redis import asyncio as aioredis
            self._async_redis = aioredis.Redis.from_url(self.settings.redis_url, decode_responses=True)
        return self._async_redis

    @cached_property
    def uow_factory(self) -> UnitOfWorkFactory:
        return UnitOfWorkFactory(self.web_db, self.core_db)

    @cached_property
    def states(self) -> RedisVmStateStore:
        return RedisVmStateStore(self.redis)

    @cached_property
    def list_cache(self) -> VmListCache:
        return VmListCache(self.redis)

    @cached_property
    def lock(self) -> RedisLock:
        return RedisLock(self.redis)

    @cached_property
    def password_hasher(self) -> BcryptPasswordHasher:
        return BcryptPasswordHasher()

    @cached_property
    def tokens(self) -> TokenService:
        return TokenService(self.settings.jwt_secret, self.settings.jwt_refresh_secret, self.clock,
                            timedelta(hours=self.settings.access_token_hours),
                            timedelta(days=self.settings.refresh_token_days))

    @cached_property
    def allocator(self) -> ResourceAllocator:
        return ResourceAllocator(self.settings.vcpu_overcommit)

    @cached_property
    def subnet_allocator(self) -> SubnetAllocator:
        return SubnetAllocator(self.uow_factory, self.cms, self.lock)

    @cached_property
    def finalizer(self) -> JobFinalizer:
        return JobFinalizer(self.publisher, self.list_cache, self.clock)

    # ------------------------------------------------------------ 서비스 (api)
    @cached_property
    def verification(self) -> VerificationService:
        return VerificationService(self.uow_factory, self.email_sender, self.clock)

    @cached_property
    def auth(self) -> AuthService:
        return AuthService(self.uow_factory, self.password_hasher, self.tokens)

    @cached_property
    def accounts(self) -> AccountService:
        return AccountService(self.uow_factory, self.password_hasher, self.verification, self.ids, self.clock)

    @cached_property
    def vm_queries(self) -> VmQueryService:
        return VmQueryService(self.uow_factory, self.states, self.list_cache, self.clock)

    @cached_property
    def vm_commands(self) -> VmCommandService:
        return VmCommandService(self.uow_factory, self.allocator, self.dispatcher, self.ids, self.clock,
                                self.list_cache)

    @cached_property
    def console(self) -> ConsoleService:
        return ConsoleService(self.uow_factory, self.guac_tokens, self.settings.guac_public_url)

    @cached_property
    def sharing(self) -> SharingService:
        return SharingService(self.uow_factory, self.publisher, self.clock, self.list_cache)

    @cached_property
    def admin_transfer(self) -> AdminTransferService:
        return AdminTransferService(self.uow_factory, self.verification, self.publisher, self.clock, self.list_cache)

    @cached_property
    def core_events(self) -> CoreEventService:
        return CoreEventService(self.uow_factory, self.states, self.publisher, self.dispatcher, self.finalizer,
                                self.clock)

    @cached_property
    def admins(self) -> AdminDirectory:
        return AdminDirectory(self.uow_factory, self.settings.admin_email_list)

    @cached_property
    def admin_notifier(self) -> AdminNotifier:
        return AdminNotifier(self.admins, self.publisher, self.email_sender, self.clock)

    @cached_property
    def core_lifecycle(self) -> CoreLifecycleService:
        return CoreLifecycleService(self.settings, self.uow_factory, self.core_factory, self.states, self.publisher,
                                    self.list_cache, self.admin_notifier, self.queue_registry, self.vm_commands,
                                    self.lock, self.clock)

    @cached_property
    def core_auth(self) -> CoreTokenAuthenticator:
        return CoreTokenAuthenticator(self.uow_factory, self.settings.core_event_token)

    @cached_property
    def core_admin(self) -> CoreAdminService:
        return CoreAdminService(self.settings, self.uow_factory)

    @cached_property
    def event_snapshot(self) -> EventSnapshotProvider:
        return EventSnapshotProvider(self.uow_factory, self.vm_queries)

    @cached_property
    def event_stream(self) -> EventStreamService:
        return EventStreamService(self.async_redis, self.event_snapshot)

    # ------------------------------------------------------------ 워커 핸들러
    @cached_property
    def worker_deps(self) -> WorkerDeps:
        return WorkerDeps(self.uow_factory, self.core_factory, self.states, self.lock, self.allocator,
                          self.finalizer, self.clock)

    @cached_property
    def vm_user(self) -> VmUserTemplate:
        s = self.settings
        return VmUserTemplate(s.vm_default_user, s.vm_default_groups, s.vm_default_password)

    @cached_property
    def create_saga(self) -> VmCreateSaga:
        return VmCreateSaga(self.worker_deps, self.cms, self.subnet_allocator, self.guac_provisioner, self.keygen,
                            self.vm_user)

    @cached_property
    def create_compensator(self) -> VmCreateCompensator:
        return VmCreateCompensator(self.worker_deps, self.cms, self.subnet_allocator, self.guac_provisioner,
                                   self.keygen, self.vm_user)

    @cached_property
    def power_handler(self) -> VmPowerHandler:
        return VmPowerHandler(self.worker_deps)

    @cached_property
    def delete_handler(self) -> VmDeleteHandler:
        return VmDeleteHandler(self.worker_deps, self.cms, self.guac_provisioner, self.core_lifecycle)

    @cached_property
    def core_sync(self) -> CoreSyncService:
        return CoreSyncService(self.uow_factory, self.core_factory, self.states, self.clock, self.core_lifecycle)

    @cached_property
    def reaper(self) -> JobReaper:
        return JobReaper(self.uow_factory, self.dispatcher, self.allocator, self.finalizer, self.clock)

    # ------------------------------------------------------------ 기동
    def register_cores(self) -> None:
        """(선택) 설정의 CORES를 core_hosts에 맞춘다. connect API 이전에 설치된 Core용 이행 수단.

        새 Core는 connect API로 등록되므로 CORES 가 비어 있으면 아무것도 하지 않는다.
        """
        from sqlalchemy.exc import IntegrityError
        for _ in range(3):  # api·워커가 동시에 기동하면 같은 행을 넣으려다 충돌할 수 있다
            try:
                with self.uow_factory() as uow:
                    for idx, (core_id, address) in enumerate(self.settings.core_endpoints.items()):
                        uow.cores.ensure(core_id, idx, address)
                    uow.commit()
                return
            except IntegrityError:
                continue
