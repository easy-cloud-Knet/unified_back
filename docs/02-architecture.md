# 02. 구조 설계 (OOP)

> 작성일: 2026-11-23 · 단계: TDD 1단계 (구현 전 설계)

## 1. 원칙

1. **계층 분리**: `api(router) → service → repository / client / infra`. 라우터는 HTTP 변환만, 규칙은 서비스에만 둡니다.
2. **의존성 주입**: 모든 서비스는 생성자에서 협력 객체를 받습니다. 전역 클라이언트·모듈 수준 연결을 두지 않습니다 (WEB-BE의 모듈 전역 `redis_client`, `requests` 직접 호출을 대체).
3. **인터페이스(추상 클래스) 경계**: 외부 시스템마다 `ABC`를 두고 실제 구현과 테스트 더블을 바꿔 끼웁니다.
   `CoreGateway`, `CmsGateway`, `GuacamoleProvisioner`, `GuacamoleTokenIssuer`, `VmStateStore`, `EventPublisher`, `JobDispatcher`, `DistributedLock`, `EmailSender`, `SshKeyGenerator`, `Clock`.
4. **조립 지점은 하나**: `app/container.py`의 `Container`가 설정을 읽어 객체 그래프를 만듭니다. FastAPI는 `Depends`로, Celery 태스크는 `Container`로 같은 서비스를 얻습니다.
5. **Celery 태스크는 얇게**: 태스크 함수는 `Container`에서 핸들러 객체를 꺼내 `handle(job_id)`만 부릅니다. 로직은 핸들러 클래스(`VmCreateSaga`, `VmPowerHandler`, `VmDeleteHandler`, `CoreSyncService`, `JobReaper`)에 있어 Celery 없이 테스트됩니다.

## 2. 디렉터리

```
unified_back/
├─ app/
│  ├─ main.py                 # 외부 API 앱 팩토리 (create_app)
│  ├─ internal_main.py        # 내부 API 앱 팩토리 (create_internal_app)
│  ├─ container.py            # Container: 객체 그래프 조립
│  ├─ config.py               # Settings (pydantic-settings)
│  ├─ domain/                 # 엔티티 상태 enum, 도메인 예외, 값 객체
│  ├─ db/                     # SQLAlchemy 모델 (web_backend / core_base / guacamole), Database
│  ├─ repositories/           # UserRepository, VmRepository, JobRepository, CoreHostRepository, ...
│  ├─ clients/                # CoreClient(+ResponseInterpreter), CmsClient, GuacamoleRestClient, GuacamoleDbProvisioner
│  ├─ infra/                  # RedisVmStateStore, RedisEventPublisher, RedisLock, SmtpEmailSender, RsaSshKeyGenerator
│  ├─ services/               # AuthService, UserService, VmQueryService, VmCommandService, SharingService,
│  │                          # AdminTransferService, ConsoleService, CoreEventService, ResourceAllocator, SubnetAllocator
│  ├─ workers/                # celery_app, tasks(얇은 함수), handlers(VmCreateSaga, VmPowerHandler, ...)
│  └─ api/                    # deps.py, routers/ (users, vms, jobs, sharing, admin_transfer, events, internal)
├─ tests/                     # unit/ (서비스·핸들러·클라이언트), api/ (TestClient), conftest.py (테스트 더블)
├─ sql/                       # 신규 테이블 마이그레이션 + 로컬 초기화 SQL
├─ docker/                    # 엔트리포인트 스크립트
├─ Dockerfile, docker-compose.yml, .env.example
└─ docs/
```

## 3. 핵심 클래스

```mermaid
classDiagram
    class VmCommandService {
        +request_create(user_id, CreateVmCommand) JobTicket
        +request_power(user_id, vm_id, PowerAction) JobTicket
        +request_delete(user_id, vm_id) JobTicket
    }
    class ResourceAllocator {
        +reserve(spec) CoreHost
        +release(core_id, spec)
    }
    class JobDispatcher {
        <<interface>>
        +dispatch(job)
    }
    class CeleryJobDispatcher
    class VmCreateSaga {
        +handle(job_id)
        -compensate(job, ctx)
    }
    class VmPowerHandler {
        +handle(job_id)
    }
    class VmDeleteHandler {
        +handle(job_id)
    }
    class CoreGateway {
        <<interface>>
        +create_vm(req)
        +boot_vm(uuid)
        +force_shutdown_vm(uuid)
        +delete_vm(uuid, type)
        +status_vm(uuid, data_type)
        +status_host(data_type)
        +all_uuid_status_list()
    }
    class CoreClient
    class CoreGatewayFactory {
        +for_core(core_id) CoreGateway
    }
    class JobRunner {
        +run(job_id, body)
    }
    class EventPublisher {
        <<interface>>
        +publish_to_users(user_ids, event, data)
    }
    class VmStateStore {
        <<interface>>
        +get(uuid)
        +apply_status(uuid, status, ts) bool
        +put_initial(...)
        +delete(uuid)
    }

    VmCommandService --> ResourceAllocator
    VmCommandService --> JobDispatcher
    JobDispatcher <|.. CeleryJobDispatcher
    VmCreateSaga --> CoreGatewayFactory
    VmPowerHandler --> CoreGatewayFactory
    VmDeleteHandler --> CoreGatewayFactory
    CoreGatewayFactory --> CoreGateway
    CoreGateway <|.. CoreClient
    VmCreateSaga --|> JobRunner
    VmPowerHandler --|> JobRunner
    VmDeleteHandler --|> JobRunner
    JobRunner --> EventPublisher
    JobRunner --> VmStateStore
```

- `JobRunner`(추상 기반 클래스)가 공통 흐름을 템플릿 메서드로 고정합니다:
  `load job → (만료·종료 상태면 skip) → lock:vm:{uuid} 획득 → state=running 발행 → execute() → succeeded/failed 기록 → 결과 이벤트 1회 발행(finally) → lock 해제`.
  하위 클래스는 `execute(job, vm)`만 구현합니다.
- `CoreResponseInterpreter`는 작업별 Core 응답 해석(4.1 표)을 메서드로 캡슐화합니다 (`is_already_running`, `is_already_off`, `is_already_deleted`).
- `VmCreateSaga`의 단계는 `CreateStep` 객체 목록(`CmsStep`, `GuacamoleStep`, `RedisStep`, `CoreStep`, `PersistStep`)입니다. 각 단계는 `run(ctx)`와 `compensate(ctx)`를 가지며, 체크포인트로 이미 끝난 단계를 건너뜁니다.

## 4. 데이터 저장소

| DB | 테이블 | 소유 |
|---|---|---|
| `web_backend` | `users`, `virtual_machines`(+`state`, `current_job_id`, `error`, `core_id`), `vm_shared_users`, `verification_codes`, `vm_admin_change_requests`, **`vm_jobs`(신규)**, **`core_hosts`(신규)** | api + worker |
| `core_base` | `InstanceType`, `os`, `inst_info`, `inst_loc`, `subnet` | 읽기: api / 쓰기: worker |
| `guacamole_db` | `guacamole_*` | worker (쓰기), api는 REST만 |
| Redis db0 | `{uuid}` 상태 JSON, `user:{id}:vms` 캐시, `lock:*` | |
| Redis db1 | Celery 브로커 | |

- `core_hosts.idx`(정수)는 기존 `inst_loc.core`(Control의 cores 배열 인덱스)와 대응합니다.
- 단위는 GiB로 통일 (`InstanceType.ram`, `disk` = GiB).

## 5. 설정 (환경 변수)

`.env.example` 참고. 주요 항목: `DATABASE_BACKEND`, `DATABASE_CORE_BASE`, `DATABASE_GUACAMOLE`, `REDIS_URL`, `CELERY_BROKER_URL`, `JWT_SECRET`, `JWT_REFRESH_SECRET`, `CORES`(`core1=10.0.0.5:8080,core2=...`), `CMS_HOST`, `GUAC_BASE_URL`, `GUAC_PUBLIC_URL`, `CORE_EVENT_TOKEN`, `VM_DEFAULT_USER/GROUPS/PASSWORD`, `CORS_ORIGINS`, `SMTP_*`.
