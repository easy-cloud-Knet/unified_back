# 06. 통합 백엔드 시스템 다이어그램

> 작성일: 2026-11-24 (2026-12-05 Core 수명주기 반영: 1.1·1.2·2.1·3.8 갱신, 2.3·3.12~3.14 추가) · 기준 코드: `unified_back` v0.1 (`app/`, `docker-compose.yml`)
> 목적: BE·Core·CMS·FE 담당자가 같은 그림을 보고 이야기하기 위한 공유 자료입니다. 자세한 계약은 [01-api-spec.md](./01-api-spec.md), 클래스 구조는 [02-architecture.md](./02-architecture.md), FE 수정 사항은 [05-fe-migration-guide.md](./05-fe-migration-guide.md)를 봅니다.

## 목차

1. 토폴로지
   - 1.1 배포 토폴로지 (컨테이너·포트)
   - 1.2 작업 큐 토폴로지 (Celery)
   - 1.3 데이터 저장소 접근 범위
   - 1.4 코드 계층 (OOP)
2. 상태 모델
   - 2.1 VM 상태 (`virtual_machines.state`)
   - 2.2 작업 상태 (`vm_jobs.state`)
   - 2.3 Core 상태 (`core_hosts.status`)
3. 시퀀스 다이어그램
   - 3.1 VM 생성 (정상)
   - 3.2 VM 생성 실패와 보상
   - 3.3 Core 콜백이 생성 실패를 늦게 알린 경우
   - 3.4 VM 시작·정지
   - 3.5 VM 삭제
   - 3.6 libvirt hook → 상태 반영 → FE 통보
   - 3.7 동시 요청 충돌 (409, 락 재시도)
   - 3.8 beat 주기 작업 (자원 동기화, 상태 보정, 멈춘 작업 정리)
   - 3.9 로그인과 SSE 구독
   - 3.10 웹 콘솔 접속
   - 3.11 공유 초대와 관리자 이전
   - 3.12 Core 설치와 최초 연결
   - 3.13 Core 끊김과 재연결
   - 3.14 Core 삭제
4. 용어·이름 대응표

---

## 1. 토폴로지

### 1.1 배포 토폴로지 (컨테이너·포트)

같은 Docker 이미지 하나를 역할(`api`, `internal`, `worker-cores`, `worker-maint`, `beat`)만 바꿔 띄웁니다 (`docker/entrypoint.sh`).

```mermaid
flowchart LR
    subgraph USER["사용자"]
        BR["브라우저"]
    end

    subgraph FEH["FE 서버"]
        NG["nginx :80/443 - 정적 파일 + /api 프록시"]
    end

    subgraph BE["백엔드 호스트 - docker compose"]
        API["api :8000 - 외부 REST + SSE"]
        INT["api-internal :8001 - 내부망 IP에만 바인드"]
        WC1["worker-cores - 등록된 모든 core.id 큐 구독"]
        WM["worker-maint - 큐 maintenance, 동시 1"]
        BEAT["beat - 반드시 1개"]
        RD[("Redis 7 - AOF, noeviction")]
    end

    subgraph DBH["DB 서버"]
        MY[("MySQL - web_backend, core_base, guacamole_db")]
    end

    subgraph INFRA["인프라 서비스"]
        CMS["CMS - IP, MAC, SDN 할당"]
        GUAC["Guacamole - 웹 콘솔"]
    end

    subgraph COREH["Core 호스트 core1"]
        CORE["KWS_Core :8080"]
        HOOK["libvirt qemu hook"]
        LV["libvirt / VM들"]
    end

    BR -->|"HTTPS"| NG
    BR -->|"콘솔 iframe/새 창"| GUAC
    NG -->|"/api/*"| API
    API --> MY
    API -->|"db0 상태, 캐시, pubsub"| RD
    API -->|"db1 작업 enqueue"| RD
    RD -->|"core.core1, core.core2 ..."| WC1
    RD -->|"maintenance"| WM
    BEAT -->|"주기 작업 enqueue"| RD
    WC1 -->|"createVM, bootVM, forceShutDownVM, deleteVM, statusVM"| CORE
    WC1 --> CMS
    WC1 --> GUAC
    WC1 --> MY
    WM -->|"statusHost, allUUIDStatusList"| CORE
    WM --> MY
    API -->|"토큰 발급 REST"| GUAC
    CORE --> LV
    LV --> HOOK
    HOOK -->|"POST /internal/core-events, Core 토큰"| INT
    CORE -.->|"설치·부팅 시 POST /internal/cores/connect, 가입 토큰"| INT
    CORE -->|"POST /vm/redis 콜백"| INT
    INT --> RD
    INT --> MY
```

| 컨테이너 | 명령 | 포트 | 수 | 비고 |
|---|---|---|---|---|
| `api` | `uvicorn app.main:app` | 8000 | 1+ | FE가 부르는 유일한 진입점. 무상태라 여러 개 가능 |
| `api-internal` | `uvicorn app.internal_main:app` | 8001 | 1+ | Core hook·콜백 전용. 공용망에 노출하지 않음 |
| `worker-cores` | `celery worker -n cores@%h -c 4` | - | 1+ | DB의 Core 큐를 모두 구독. Core가 connect 하면 api-internal 이 `add_consumer` 로 구독 추가, beat 가 60초마다 보정 |
| (선택) `worker-core-<id>` | `celery worker -Q core.<id> -c 2` | - | Core당 0/1 | 특정 Core 전용 워커가 필요할 때 |
| `worker-maint` | `celery worker -Q maintenance -c 1` | - | 1 | 주기 작업 실행 |
| `beat` | `celery beat` | - | **정확히 1** | 2개면 주기 작업이 두 번 들어감 |
| `redis` | `redis-server --appendonly yes` | 내부 | 1 | db0 상태·pubsub, db1 브로커 |
| `mysql` | `--profile local`일 때만 | 3306 | 0/1 | 운영은 외부 MySQL |

### 1.2 작업 큐 토폴로지 (Celery)

```mermaid
flowchart LR
    subgraph PRODUCERS["작업을 넣는 쪽"]
        API["api - VmCommandService"]
        INT["api-internal - CoreEventService"]
        REAP["JobReaper - 재투입"]
        BEAT["beat"]
    end

    subgraph BROKER["Redis db1 브로커"]
        Q1["core.core1"]
        Q2["core.core2"]
        QM["maintenance"]
    end

    subgraph WORKERS["워커"]
        W1["worker-cores (cores@host)"]
        WM["worker-maint"]
    end

    API -->|"vm.create, vm.start, vm.shutdown, vm.delete"| Q1
    API --> Q2
    INT -->|"vm.compensate_create"| Q1
    REAP -->|"같은 task_id로 다시 넣기"| Q1
    BEAT -->|"fanout_core_sync 30초, fanout_vm_sync 60초"| QM
    BEAT -->|"ensure_core_queues 60초, reap_jobs 60초"| QM
    WM -.->|"fanout: Core마다 sync_core, sync_vm_states"| QM
    INT -.->|"connect 시 add_consumer core.id"| W1
    Q1 --> W1
    Q2 --> W1
    QM --> WM
    WM -.->|"reap_jobs 안에서"| REAP
```

- **Core마다 큐를 분리**해서 한 Core가 느려져도 다른 Core 작업이 밀리지 않습니다.
- Core 목록의 원천은 DB `core_hosts`입니다 (Core는 connect API로 런타임에 추가됨). 그래서 beat 스케줄에 Core를 고정하지 않고 fanout 작업이 DB의 Core마다 나눠 넣습니다.
- 결과 백엔드는 쓰지 않습니다. 작업의 진실 원천은 **MySQL `vm_jobs`** 입니다.
- `acks_late` + `reject_on_worker_lost`: 워커가 죽으면 메시지가 큐로 돌아옵니다. 핸들러는 `vm_jobs.checkpoint`로 이미 끝난 단계를 건너뛰므로 다시 실행돼도 안전합니다.

| task | 만료(expires) | 재시도 | time_limit | Core read timeout |
|---|---|---|---|---|
| `vm.create` | 600s | 5 | 660s | 180s |
| `vm.delete` | 1800s | 5 | 330s | 60s |
| `vm.start`, `vm.shutdown` | 120s | 3 | 90s | 30s |
| `vm.compensate_create` | 3600s | 5 | 330s | 60s |

### 1.3 데이터 저장소 접근 범위

```mermaid
flowchart TB
    subgraph COMP["컴포넌트"]
        API["api"]
        INT["api-internal"]
        WK["worker-core"]
        WM["worker-maint"]
    end

    subgraph MYSQL["MySQL"]
        WB["web_backend - users, virtual_machines, vm_shared_users, vm_jobs, core_hosts, verification_codes, vm_admin_change_requests"]
        CB["core_base - InstanceType, os, inst_info, inst_loc, subnet"]
        GD["guacamole_db - guacamole_*"]
    end

    subgraph REDIS["Redis"]
        R0["db0 - uuid 상태 JSON, user:id:vms 캐시, lock:*"]
        PS["db0 pubsub - user:id:events"]
        R1["db1 - Celery 브로커"]
    end

    API -->|"읽기/쓰기"| WB
    API -->|"카탈로그 읽기"| CB
    API -->|"읽기"| R0
    API -->|"SUBSCRIBE, PUBLISH 초대"| PS
    API -->|"enqueue"| R1
    INT -->|"job 실패 기록"| WB
    INT -->|"status 반영"| R0
    INT -->|"PUBLISH vm.status, vm.job"| PS
    WK -->|"job, VM 상태"| WB
    WK -->|"inst_info, subnet 쓰기"| CB
    WK -->|"연결 정보 쓰기/삭제"| GD
    WK -->|"상태 생성/삭제, 락"| R0
    WK -->|"PUBLISH vm.job"| PS
    WM -->|"core_hosts, VM 상태 보정"| WB
    WM --> R0
```

### 1.4 코드 계층 (OOP)

```mermaid
flowchart TB
    subgraph ENTRY["진입점"]
        R["api/routers - users, vms, misc, internal"]
        T["workers/tasks - 얇은 Celery 함수"]
    end
    C["Container - 객체 조립 지점"]
    subgraph SVC["서비스·핸들러"]
        S1["AccountService, VmCommandService, VmQueryService, SharingService, AdminTransferService, ConsoleService, CoreEventService, EventStreamService"]
        H1["JobRunner 템플릿 - VmCreateSaga, VmPowerHandler, VmDeleteHandler, VmCreateCompensator"]
        H2["CoreSyncService, JobReaper"]
    end
    subgraph PORTS["추상 경계 ABC"]
        P["CoreGateway, CmsGateway, GuacamoleProvisioner, GuacamoleTokenIssuer, VmStateStore, EventPublisher, JobDispatcher, DistributedLock, EmailSender, Clock"]
    end
    subgraph IMPL["구현"]
        I1["CoreClient, CmsClient, Guacamole REST/DB"]
        I2["RedisVmStateStore, RedisEventPublisher, RedisLock, CeleryJobDispatcher"]
        I3["UnitOfWork + Repository - SQLAlchemy"]
    end

    R --> C
    T --> C
    C --> S1
    C --> H1
    C --> H2
    S1 --> PORTS
    H1 --> PORTS
    H2 --> PORTS
    S1 --> I3
    H1 --> I3
    PORTS -.->|"구현"| I1
    PORTS -.->|"구현"| I2
```

테스트에서는 `tests/fakes.py`의 가짜 구현을 같은 ABC 자리에 끼웁니다.

---

## 2. 상태 모델

### 2.1 VM 상태 (`virtual_machines.state`)

`state`는 **백엔드가 관리하는 수명 주기**이고, Redis의 `status`(`started begin`, `stopped end` 등)는 **libvirt가 알려준 실제 전원 상태**입니다. 둘은 따로 갱신됩니다.

```mermaid
stateDiagram-v2
    [*] --> creating: POST /api/vm 202
    creating --> running: vm.create 성공
    creating --> failed: 생성 실패, 보상 완료
    running --> stopped: vm.shutdown 성공 / sync 보정
    stopped --> running: vm.start 성공 / sync 보정
    running --> deleting: DELETE 202
    stopped --> deleting: DELETE 202
    failed --> deleting: DELETE 202
    deleting --> deleted: Core 삭제 확인 후 정리
    deleting --> failed: deleteVM 실패
    running --> disconnected: Core 끊김
    stopped --> disconnected: Core 끊김
    disconnected --> running: 재연결, Core에서 실행 중
    disconnected --> stopped: 재연결, Core에서 꺼짐
    disconnected --> failed: 재연결했는데 Core에 VM 없음
    disconnected --> deleting: Core 삭제 결정 delete_vms
    deleted --> [*]
```

- 시작·정지 작업 중에도 `state`는 `running`/`stopped` 그대로이고 `current_job_id`만 채워집니다. `creating`, `deleting`은 "바쁨"으로 보고 새 명령을 409로 막습니다.
- 시작 실패 콜백이 오면 `stopped`, 정지 실패 콜백이 오면 `running`으로 되돌립니다 (`CoreEventService.STATE_AFTER_FAILURE`).
- `disconnected`는 "꺼짐(`stopped`)"과 다른 "연결 끊김"이며 시작·정지·삭제·콘솔이 409입니다 (회의 결정 2).

### 2.2 작업 상태 (`vm_jobs.state`)

```mermaid
stateDiagram-v2
    [*] --> queued: API가 행 생성 후 enqueue
    queued --> running: 워커가 락 획득
    queued --> queued: reaper 재투입 (최대 2회)
    queued --> failed: enqueue timeout
    running --> running: TransientJobError 재시도 (backoff)
    running --> succeeded: execute 완료
    running --> compensating: 마지막 시도 실패 / PermanentJobError
    compensating --> failed: 보상 끝
    running --> failed: Core 콜백이 실패 통보
    succeeded --> [*]
    failed --> [*]
```

상태가 바뀔 때마다 `JobFinalizer`가 VM 구성원 전원에게 `vm.job` 이벤트를 한 번 발행합니다.

### 2.3 Core 상태 (`core_hosts.status`)

```mermaid
stateDiagram-v2
    [*] --> active: connect (신규)
    active --> disconnected: 상태 확인 3회 연속 실패
    disconnected --> active: connect 또는 heartbeat + VM 대조 일치
    active --> decommissioning: 삭제 요청 (Core 또는 관리자)
    disconnected --> decommissioning: 삭제 요청 (관리자)
    decommissioning --> active: 취소 (Core 응답)
    decommissioning --> disconnected: 취소 (Core 무응답)
    decommissioning --> removed: delete_vms 후 마지막 VM 삭제
    removed --> [*]
```

새 VM은 `active`이고 응답 중인 Core에만 배치합니다.

---

## 3. 시퀀스 다이어그램

### 3.1 VM 생성 (정상)

```mermaid
sequenceDiagram
    autonumber
    participant FE as FE
    participant API as api
    participant DB as MySQL
    participant BR as Redis 브로커
    participant W as worker-core1
    participant CMS as CMS
    participant GU as Guacamole
    participant RS as Redis 상태
    participant CO as Core
    participant PS as Redis pubsub

    FE->>API: POST /api/vm/ {name, os_id, type_id}
    API->>DB: InstanceType, os 확인
    API->>DB: core_hosts SELECT FOR UPDATE, 여유 메모리 최대 Core 예약
    API->>DB: virtual_machines state creating, vm_jobs queued (한 트랜잭션)
    API->>BR: send_task vm.create queue core.core1 task_id job_id
    API-->>FE: 202 {vm_id, job_id, state creating}

    BR->>W: vm.create(job_id)
    W->>DB: job 읽기, 종료 상태면 skip
    W->>RS: SET lock:vm:uuid NX PX
    W->>DB: job running, attempts+1
    W->>PS: vm.job running
    W->>CMS: 서브넷 할당 (checkpoint에 ip 있으면 생략)
    CMS-->>W: ip, mac, sdn_uuid
    W->>DB: checkpoint done cms
    W->>GU: SSH 키 생성 후 연결 정보 등록
    W->>DB: checkpoint done guac
    W->>RS: uuid 상태 JSON 생성 (status unknown)
    W->>DB: checkpoint core_attempted true
    W->>CO: POST /createVM
    CO-->>W: 200
    W->>DB: core_base inst_info 저장, checkpoint done persisted
    W->>DB: job succeeded, VM state running, current_job_id NULL
    W->>PS: vm.job succeeded
    W->>RS: lock 해제
    PS-->>API: SSE 구독자에게 전달
    API-->>FE: event vm.job
```

### 3.2 VM 생성 실패와 보상

```mermaid
sequenceDiagram
    autonumber
    participant BR as Redis 브로커
    participant W as worker-core1
    participant DB as MySQL
    participant CO as Core
    participant CMS as CMS
    participant GU as Guacamole
    participant RS as Redis 상태
    participant PS as Redis pubsub

    BR->>W: vm.create(job_id) 시도 n
    W->>DB: checkpoint 읽기 - done [cms, guac, redis]
    Note over W: 끝난 단계는 건너뛰고 core 단계부터 이어서 실행
    W->>CO: POST /createVM
    alt 503 / 연결 실패 (일시 장애)
        CO--xW: 실패
        W->>CO: statusVM 으로 도메인 존재 확인
        CO-->>W: 없음
        alt 재시도 남음
            W->>DB: job.error 기록
            W->>BR: self.retry (지수 backoff)
        else 마지막 시도
            W->>DB: job compensating
        end
    else 409 이미 존재
        CO-->>W: 409
        Note over W: 이전 시도가 성공한 것으로 보고 다음 단계 진행
    else 400 요청 거부 (영구 실패)
        CO-->>W: 400
        W->>DB: job compensating
    end
    opt 보상 (역순, 각 단계 실패해도 계속)
        W->>DB: core_base inst_info 삭제 (persisted 였다면)
        W->>CO: deleteVM (core_attempted 였다면, 404는 무시)
        W->>RS: uuid 상태 삭제
        W->>GU: 연결 정보 삭제
        W->>CMS: IP 반환
        W->>DB: core_hosts 예약 반환, checkpoint compensated
        W->>DB: job failed, VM state failed
        W->>PS: vm.job failed {error}
    end
```

### 3.3 Core 콜백이 생성 실패를 늦게 알린 경우

Core가 `createVM`에 200을 준 뒤 부팅 단계에서 실패하면 `POST /vm/redis`로 작업 실패를 알립니다 (payload 형식은 Core 팀 확인 필요, [04-progress.md](./04-progress.md) 5장).

```mermaid
sequenceDiagram
    autonumber
    participant CO as Core
    participant INT as api-internal
    participant DB as MySQL
    participant PS as Redis pubsub
    participant BR as Redis 브로커
    participant W as worker-core1

    CO->>INT: POST /vm/redis {uuid, operation createVM, code, errorType, message}
    INT->>INT: CallbackParser - 키 대소문자, 구분자 정규화
    INT->>DB: 해당 VM의 최신 create job 조회
    alt job 이미 failed
        INT-->>CO: 200 {result ignored}
    else
        INT->>DB: job failed, VM state failed, error "Core: ..."
        INT->>PS: vm.job failed
        INT->>BR: vm.compensate_create(job_id)
        INT-->>CO: 200 {result job_failed}
        BR->>W: compensate_create
        W->>W: lock 획득 후 VmCreateCompensator.undo_all
        Note over W: 3.2의 보상 단계와 같음. compensated, reservation_released 플래그로 한 번만 실행
    end
```

### 3.4 VM 시작·정지

```mermaid
sequenceDiagram
    autonumber
    participant FE as FE
    participant API as api
    participant DB as MySQL
    participant BR as Redis 브로커
    participant W as worker-core1
    participant CO as Core
    participant RS as Redis 상태
    participant PS as Redis pubsub

    FE->>API: PATCH /api/vm/{id}/state {state run 또는 stop}
    API->>DB: VM SELECT FOR UPDATE, 구성원 확인
    alt 바쁨 또는 진행 중 job 있음
        API-->>FE: 409 job in progress
    else
        API->>DB: vm_jobs queued, current_job_id 설정
        API->>BR: vm.start 또는 vm.shutdown
        API-->>FE: 202 {job_id, status accepted}
        BR->>W: 작업 실행
        W->>RS: lock:vm:uuid 획득
        W->>PS: vm.job running
        alt start
            W->>CO: POST /bootVM
        else stop
            W->>CO: POST /forceShutDownVM
        end
        alt 200
            CO-->>W: 200
        else 그 외 HTTP 오류
            CO-->>W: 오류
            W->>CO: statusVM 으로 현재 상태 확인
            Note over W: 이미 목표 상태면 성공 (멱등), 아니면 재시도
        else 404 / 400
            CO-->>W: 404 / 400
            Note over W: 영구 실패, job failed
        end
        W->>DB: job succeeded, VM state running 또는 stopped
        opt stop 성공
            W->>RS: status stopped end 반영
        end
        W->>PS: vm.job succeeded
    end
    Note over CO,PS: 실제 전원 상태(started begin 등)는 3.6 hook 경로로 따로 도착
```

### 3.5 VM 삭제

```mermaid
sequenceDiagram
    autonumber
    participant FE as FE
    participant API as api
    participant DB as MySQL
    participant BR as Redis 브로커
    participant W as worker-core1
    participant CO as Core
    participant CMS as CMS
    participant GU as Guacamole
    participant RS as Redis 상태
    participant PS as Redis pubsub

    FE->>API: DELETE /api/vm/{id}
    API->>DB: VM FOR UPDATE, owner 확인
    alt owner 아님
        API-->>FE: 403
    else 진행 중 job
        API-->>FE: 409
    else
        API->>DB: VM state deleting, vm_jobs queued
        API->>BR: vm.delete
        API-->>FE: 202 {job_id, state deleting}
        BR->>W: vm.delete
        W->>CO: POST /deleteVM
        alt 200 또는 404 (이미 없음)
            CO-->>W: 성공으로 처리
            Note over W: Core 삭제가 확정된 뒤에만 정리. 각 정리 실패는 로그만 남김
            W->>CMS: IP 반환
            W->>DB: core_base inst_info 삭제
            W->>GU: 연결 정보 삭제
            W->>RS: uuid 상태 삭제
            W->>DB: 예약 반환 (생성 실패로 이미 반환됐으면 생략)
            W->>DB: job succeeded, VM state deleted
            W->>PS: vm.job succeeded
        else 400
            W->>DB: job failed, VM state failed
            W->>PS: vm.job failed
        end
    end
```

### 3.6 libvirt hook → 상태 반영 → FE 통보

```mermaid
sequenceDiagram
    autonumber
    participant LV as libvirt
    participant HK as qemu hook
    participant INT as api-internal
    participant RS as Redis 상태
    participant DB as MySQL
    participant PS as Redis pubsub
    participant API as api SSE
    participant FE as FE

    LV->>HK: qemu hook (uuid, event started, sub begin)
    HK->>HK: spool 에 밀린 이벤트 먼저 재전송
    HK->>INT: POST /internal/core-events {uuid, event, sub, ts, core_id}, X-Core-Token
    alt 토큰 불일치 또는 api-internal 응답 없음
        INT-->>HK: 401 / 시간 초과 (2초)
        HK->>HK: spool 에 저장해 다음 hook 때 재전송, exit 0 (VM 시작을 막지 않음)
    else
        INT->>RS: WATCH uuid, ts가 저장된 time보다 클 때만 status 변경
        alt 오래된 이벤트
            INT-->>HK: 200 {result ignored}
        else 반영됨
            INT->>DB: VM 구성원 (owner + 수락한 공유 사용자)
            INT->>PS: PUBLISH user:id:events vm.status
            INT-->>HK: 200 {result updated}
            PS-->>API: 메시지
            API-->>FE: event vm.status {vm_uuid, status, ts}
        end
    end
```

기존 형식 `POST /vm/redis {UUID, status}`도 같은 경로로 처리합니다 (ts는 수신 시각).

### 3.7 동시 요청 충돌 (409, 락 재시도)

```mermaid
sequenceDiagram
    autonumber
    participant A as 사용자 A
    participant B as 공유 사용자 B
    participant API as api
    participant DB as MySQL
    participant W as worker-core1
    participant RS as Redis 락

    A->>API: PATCH state run
    API->>DB: VM 행 FOR UPDATE, 진행 중 job 없음
    API->>DB: job1 queued
    API-->>A: 202 job1
    B->>API: PATCH state stop
    API->>DB: VM 행 FOR UPDATE, job1 진행 중
    API-->>B: 409 job in progress

    Note over W,RS: 같은 VM 작업이 워커에 동시에 도착한 경우 (재전달 등)
    W->>RS: SET lock:vm:uuid NX
    RS-->>W: 실패 (다른 작업이 보유)
    W->>W: RetryableJobError, 5초 후 재시도
```

### 3.8 beat 주기 작업

```mermaid
sequenceDiagram
    autonumber
    participant BT as beat
    participant WM as worker-maint
    participant CO as Core
    participant DB as MySQL
    participant RS as Redis
    participant BR as Redis 브로커

    loop 30초마다
        BT->>WM: maint.fanout_core_sync
        WM->>DB: removed 아닌 Core 목록
        WM->>BR: Core마다 maint.sync_core(core_id)
        BR->>WM: maint.sync_core(core_id)
        WM->>CO: statusHost 0, 1, 2 (CPU, 메모리, 디스크)
        alt 성공
            WM->>DB: core_hosts total 갱신, fail_count 0
            opt Core가 disconnected 였음
                Note over WM: 3.13의 재연결 판정 (heartbeat)
            end
        else 실패
            WM->>DB: fail_count+1
            opt 3회 연속이고 active
                Note over WM: 3.13의 끊김 처리
            end
        end
    end
    loop 60초마다
        BT->>WM: maint.ensure_core_queues
        WM->>BR: worker-cores 에 add_consumer (빠진 Core 큐 보정)
    end
    loop 60초마다, Core별 (fanout_vm_sync 경유, active Core만)
        BT->>WM: maint.sync_vm_states(core_id)
        WM->>CO: allUUIDStatusList
        WM->>DB: 그 Core의 VM 목록 (creating, deleting, disconnected 는 건너뜀)
        WM->>RS: 실제 전원 상태와 다르면 status 보정
        WM->>DB: running / stopped 보정
        Note over WM: DB에만 있거나 Core에만 있는 VM은 경고 로그
    end
    loop 60초마다
        BT->>WM: maint.reap_jobs
        WM->>DB: 1분 넘게 queued 인 job
        alt enqueue_count 2 미만
            WM->>BR: 같은 job 다시 dispatch
        else
            WM->>DB: job failed "enqueue timeout", 생성이면 예약 반환
        end
    end
```

각 주기 작업은 Redis 락으로 동시에 하나만 실행됩니다.

### 3.9 로그인과 SSE 구독

```mermaid
sequenceDiagram
    autonumber
    participant FE as FE
    participant API as api
    participant DB as MySQL
    participant RS as Redis
    participant PS as Redis pubsub

    FE->>API: POST /api/users/login {email, password}
    API->>DB: 사용자 조회, bcrypt 검증
    API-->>FE: 200 {access_token, refresh_token}
    FE->>FE: 쿠키 accessToken 저장
    FE->>API: GET /api/events/stream (쿠키 accessToken)
    API->>API: JWT 검증 (Clock 기준 만료 확인)
    API->>PS: SUBSCRIBE user:id:events
    API->>DB: 내 VM, 진행 중 job, 받은 초대
    API->>RS: VM 상태
    API-->>FE: retry 3000 + event snapshot
    loop
        alt 이벤트 도착
            PS-->>API: vm.job / vm.status / invitation / admin_req
            API-->>FE: 같은 이름의 SSE event
        else 30초 무소식
            API-->>FE: event ping
        end
    end
    Note over FE,API: access 만료 시 POST /api/users/refresh-access-token 후 다시 연결하면 snapshot 부터 다시 받음
```

### 3.10 웹 콘솔 접속

```mermaid
sequenceDiagram
    autonumber
    participant FE as FE
    participant API as api
    participant DB as MySQL
    participant GU as Guacamole

    FE->>API: GET /api/vm/{id}/connect
    API->>DB: VM 조회, 구성원 확인
    alt 구성원 아님
        API-->>FE: 403
    else state 가 running / stopped 아님
        API-->>FE: 409 VM is creating
    else
        API->>DB: core_base inst_info.guac_pass
        API->>GU: POST /api/tokens (vm_id, guac_pass)
        alt 실패
            API-->>FE: 502 Guacamole error
        else
            GU-->>API: authToken
            API-->>FE: 200 {url GUAC_PUBLIC_URL?token=...}
            FE->>GU: 새 창으로 url 열기
        end
    end
```

### 3.11 공유 초대와 관리자 이전

```mermaid
sequenceDiagram
    autonumber
    participant OW as 소유자
    participant API as api
    participant DB as MySQL
    participant SM as SMTP
    participant PS as Redis pubsub
    participant IV as 상대 사용자

    rect rgb(240, 245, 255)
    Note over OW,IV: 공유 초대
    OW->>API: POST /api/vm/{id}/shared-users?email=...
    API->>DB: owner 확인, vm_shared_users pending
    API->>PS: PUBLISH user:invitee:events invitation
    API-->>OW: 200
    PS-->>IV: SSE invitation
    IV->>API: PATCH /api/vm/{id}/shared-users/accept
    API->>DB: status accepted
    API-->>IV: 200
    Note over IV: 이후 이 사용자도 vm.job, vm.status 이벤트를 받음
    end

    rect rgb(245, 255, 240)
    Note over OW,IV: 관리자 이전
    OW->>API: POST /api/vm/{id}/admin/change-request?new_admin_email=...
    API->>DB: vm_admin_change_requests pending
    API->>SM: 인증 코드 메일
    API->>PS: PUBLISH user:new:events admin_req
    API-->>OW: 200
    PS-->>IV: SSE admin_req
    IV->>API: POST /api/vm/{id}/admin/verify?code=...
    API->>DB: 코드 확인, owner 변경, 요청 approved
    API-->>IV: 200
    end
```

---

### 3.12 Core 설치와 최초 연결 (회의 결정 1)

```mermaid
sequenceDiagram
    autonumber
    participant OP as 운영자
    participant API as 백 (api 컨테이너)
    participant SH as Core 설치 스크립트
    participant INT as api-internal
    participant DB as MySQL
    participant CO as Core API
    participant BR as Redis 브로커
    participant WC as worker-cores
    participant AD as 관리자 (SSE)

    OP->>API: docker compose run --rm api join-info
    API-->>OP: CORE_JOIN_URL, CORE_JOIN_TOKEN
    OP->>SH: kws-core-connect.sh --install (URL, 토큰, CORE_ADDRESS 입력)
    SH->>INT: POST /internal/cores/connect {machine_id, address, hostname}, X-Join-Token
    INT->>INT: 가입 토큰 확인 (틀리면 401)
    INT->>CO: GET /allUUIDStatusList (vms 를 안 보냈을 때)
    CO-->>INT: VM 목록
    INT->>DB: machine_id 로 기존 Core 조회 - 없음
    INT->>DB: 같은 주소의 미등록 Core(CORES 이행) 조회 - 없으면 신규
    INT->>DB: core_hosts 추가 coreN, idx, token_hash, status active
    INT->>CO: statusHost 0,1,2 - 용량 기록
    INT->>BR: add_consumer core.coreN (cores@ 워커에게)
    BR-->>WC: core.coreN 구독 시작
    INT-->>AD: core.alert connected
    INT-->>SH: 200 {core_id, core_token, result new, events_url, callback_url}
    SH->>SH: /etc/kws/hook.env 작성 (KWS_CORE_TOKEN, CORE_ID, KWS_EVENTS_URL)
    Note over SH: 이후 libvirt hook 과 콜백은 이 Core 토큰으로 인증
```

### 3.13 Core 끊김과 재연결 (회의 결정 2)

```mermaid
sequenceDiagram
    autonumber
    participant WM as worker-maint
    participant CO as Core
    participant DB as MySQL
    participant RS as Redis 상태
    participant PS as Redis pubsub
    participant FE as 사용자 FE
    participant AD as 관리자
    participant INT as api-internal

    loop 30초마다
        WM->>CO: statusHost
        CO--xWM: 응답 없음
        WM->>DB: fail_count+1
    end
    Note over WM: 3회 연속 실패
    WM->>DB: Core disconnected, running/stopped VM 전부 disconnected
    WM->>PS: vm.state disconnected (VM 구성원)
    PS-->>FE: VM "연결 끊김", 조작 불가
    WM->>AD: core.alert disconnected + 메일

    alt Core 재부팅 (kws-core-connect.service)
        CO->>INT: POST /internal/cores/connect {machine_id 같음}
        INT->>DB: machine_id 로 Core 찾음, lost = disconnected VM들
        INT->>CO: allUUIDStatusList
        alt lost 가 없거나 Core 보고와 겹침 (같은 Core)
            INT->>DB: VM 복구 - Core에 있으면 running/stopped, 없으면 failed
            INT->>RS: 전원 상태 반영
            INT->>DB: Core active, 새 토큰
            INT->>PS: vm.state running/stopped/failed
            INT-->>AD: core.alert reconnected
            INT-->>CO: 200 {result reconnected, restored, missing, unknown}
        else 하나도 안 겹침 (다른 Core)
            INT->>DB: 기존 Core는 disconnected 유지, machine_id 비움
            INT->>DB: 새 Core coreM 등록
            INT-->>AD: core.alert replaced (기존 Core 삭제 처리 필요)
            INT-->>CO: 200 {result new, core_id coreM}
        end
    else 네트워크만 복구 (connect 호출 없음)
        WM->>CO: statusHost 성공
        WM->>CO: allUUIDStatusList
        WM->>DB: 같은 VM 대조. 일치하면 재연결, 아니면 disconnected 유지
        WM-->>AD: core.alert reconnected 또는 mismatch
    end
```

### 3.14 Core 삭제 (회의 결정 3)

```mermaid
sequenceDiagram
    autonumber
    participant CO as Core 삭제 스크립트
    participant INT as api-internal
    participant AD as 관리자 페이지
    participant API as api
    participant DB as MySQL
    participant BR as Redis 브로커
    participant W as worker-cores
    participant PS as Redis pubsub

    alt Core가 자동 요청
        CO->>INT: POST /internal/cores/decommission {reason}, Core 토큰
    else 관리자가 요청
        AD->>API: POST /api/admin/cores/{id}/decommission
    end
    INT->>DB: Core decommissioning (새 VM 배치 제외)
    INT-->>AD: core.alert decommission_requested {vm_count} + 메일 "삭제 또는 마이그레이션 선택"
    AD->>API: POST .../decommission/decision {action}
    alt migrate
        API-->>AD: 501 (snapshot 미구현, 요청은 유지)
    else delete_vms
        loop Core의 VM마다
            alt 진행 중 작업 없음
                API->>DB: VM deleting, vm_jobs queued (요청자 관리자)
                API->>BR: vm.delete
            else 작업 중
                Note over API: skipped 로 응답, 나중에 다시 결정
            end
        end
        API->>PS: vm.state deleting (VM 구성원)
        API-->>AD: 202 {deleting, skipped}
        BR->>W: vm.delete
        alt Core 응답
            W->>W: deleteVM 후 CMS·Guacamole·Redis·core_base 정리
        else Core 무응답 (이미 내려감)
            W->>W: Core 호출 건너뛰고 백 쪽 자원만 정리
        end
        W->>DB: VM deleted
        opt 마지막 VM
            W->>DB: Core removed, 토큰 삭제
            W->>BR: cancel_consumer core.id
            W-->>AD: core.alert removed
        end
    end
```

---

## 4. 용어·이름 대응표

| 이 문서 | 코드 | 기존 시스템 |
|---|---|---|
| 작업(job) | `vm_jobs`, `JobRunner` | 없음 (Control이 동기 처리) |
| Core 예약 | `ResourceAllocator`, `core_hosts.reserved_*` | Control `resource_manager.go` |
| Core 큐 | `core.<core_id>` | Control → Core 직접 HTTP |
| 상태 JSON | Redis db0 `{uuid}` | Control Redis 같은 키 |
| hook 이벤트 | `POST /internal/core-events` | Core hook → `POST /vm/redis` |
| 사용자 이벤트 | `user:{id}:events` + `/api/events/stream` | WEB-BE `finish_shared_user_feature` 초대 SSE |
| Core API | `createVM`, `bootVM`, `forceShutDownVM`, `deleteVM`, `statusVM`, `statusHost`, `allUUIDStatusList` | Core main의 `BOOTVM`, `DeleteVM` 등 옛 이름 |
