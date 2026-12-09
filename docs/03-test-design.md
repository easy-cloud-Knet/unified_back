# 03. 테스트 설계 (TDD)

> 작성일: 2026-11-23 · 단계: TDD 1단계. 아래 케이스를 **먼저 테스트 코드로 작성(Red)** 한 뒤 구현(Green)합니다.

## 1. 전략

| 층 | 대상 | 도구 | 외부 의존 |
|---|---|---|---|
| 단위 | 서비스, 사가/핸들러, 응답 해석, 해시·서브넷 계산 | pytest | 전부 테스트 더블 |
| 클라이언트 | `CoreClient`, `CmsClient`, `GuacamoleRestClient` | `httpx.MockTransport` | 없음 |
| API | 라우터 + 서비스 + 리포지토리 | FastAPI `TestClient` | SQLite(in-memory), fakeredis, `FakeCore`, `RecordingDispatcher` |
| 워커 통합 | 디스패치 → 핸들러 실행 | `InlineDispatcher`(즉시 실행) | SQLite, fakeredis, `FakeCore` |
| 배포 스모크 | Docker 이미지 빌드, 앱 import | `docker build`, `docker compose config` | Docker |

- **테스트 더블** (`tests/fakes.py`): `FakeCore`(상태 기계: 도메인 dict, 실패 주입), `FakeCms`, `FakeGuacProvisioner`, `FakeGuacTokenIssuer`, `RecordingPublisher`, `RecordingDispatcher`, `InlineDispatcher`, `FakeEmailSender`, `FakeKeyGenerator`, `FixedClock`.
- DB: 테스트마다 새 SQLite 엔진 3개(web/core_base/guac)에 ORM 메타데이터로 테이블 생성.
- 목표: 서비스·핸들러 분기 커버리지 우선. 각 케이스 ID는 테스트 함수 docstring에 표기합니다.

## 2. 케이스

### 2.1 인증·사용자 (`tests/api/test_users.py`, `tests/unit/test_security.py`)

| ID | 케이스 | 기대 |
|---|---|---|
| U-01 | 회원가입 후 로그인 | 200, access/refresh 토큰, user 정보 |
| U-02 | 같은 이메일 재가입 | 400 |
| U-03 | 없는 이메일 로그인 | 404 |
| U-04 | 틀린 비밀번호 | 401 |
| U-05 | 토큰 없이 보호 API | 401 |
| U-06 | `/token` (Swagger form) | 200 bearer |
| U-07 | refresh 토큰으로 access 재발급 / 잘못된 토큰 | 200 / 401 |
| U-08 | send-email → verify-code (FakeEmailSender가 코드 캡처) | 200, 재사용 시 400 |
| U-09 | reset-password 후 새 비밀번호 로그인 | 200 |
| U-10 | bcrypt 해시 검증, JWT 만료 | 단위 |

### 2.2 VM 생성 접수 (`tests/api/test_vm_commands.py`)

| ID | 케이스 | 기대 |
|---|---|---|
| C-01 | 정상 생성 | 202, `virtual_machines.state=creating`, `vm_jobs(op=create, queued)`, `core_hosts.reserved_*` 증가, 디스패처가 `core.core1` 큐로 1회 호출 |
| C-02 | 없는 type_id / os_id | 400, VM·작업 행 없음 |
| C-03 | 모든 Core 용량 부족 또는 `is_alive=false` | 409 `no capacity`, 예약 변화 없음 |
| C-04 | 두 Core 중 여유가 큰 Core 선택 | 선택된 Core 큐로 디스패치 |
| C-05 | 브로커 장애 (dispatcher 예외) | 202 유지, 작업은 `queued`로 남음 (reaper 대상) |

### 2.3 VM 명령 접수 (`tests/api/test_vm_commands.py`)

| ID | 케이스 | 기대 |
|---|---|---|
| P-01 | owner가 run | 202, op=start 작업, VM의 core 큐로 디스패치 |
| P-02 | accepted 공유자가 stop | 202 |
| P-03 | 무관한 사용자가 run | 403 |
| P-04 | 진행 중 작업이 있는 VM에 run | 409 `job in progress` |
| P-05 | 잘못된 state 값 | 400 |
| P-06 | terminate / DELETE를 공유자가 요청 | 403 |
| P-07 | owner DELETE | 202, `state=deleting` |
| P-08 | creating 상태 VM 삭제 | 409 |
| P-09 | 없는 VM | 404 |

### 2.4 VM 조회 (`tests/api/test_vm_queries.py`)

| ID | 케이스 | 기대 |
|---|---|---|
| Q-01 | 소유 VM + 공유 VM 목록, Redis 상태·IP·uptime 병합 | `is_owner` admin/user, `status` 반영 |
| Q-02 | Redis 키 없음 | `status="unknown"` |
| Q-03 | 상세 조회 권한 (member 아님) | 403 |
| Q-04 | 상세 조회에 `state`, `current_job_id`, `error` 포함 | 200 |
| Q-05 | 옵션 조회 (InstanceType, os) | 200 |
| Q-06 | 작업 조회 `/api/jobs/{id}` member / 비member | 200 / 403 |
| Q-07 | connect: running VM → Guacamole 토큰 URL | 200 `url` 포함 토큰 |
| Q-08 | connect: 비member | 403 |

### 2.5 공유·관리자 이전 (`tests/api/test_sharing.py`)

| ID | 케이스 | 기대 |
|---|---|---|
| S-01 | owner 초대 → `invitation` 이벤트가 초대받은 사용자 채널에 발행 | 200 |
| S-02 | 자기 자신 초대 / 중복 초대 | 400 |
| S-03 | rejected 후 재초대 | `Re-invitation sent (pending)` |
| S-04 | 수락 → 목록 조회에 공유 VM 포함 | 200 |
| S-05 | 7일 지난 초대 수락 | 400, status=rejected |
| S-06 | 탈퇴 / owner 탈퇴 시도 | 200 / 400 |
| S-07 | owner의 강제 제거, 비owner 강제 제거 | 200 / 403 |
| S-08 | 공유자 목록 member/비member | 200 / 403 |
| S-09 | 관리자 변경 요청 → 코드 검증 → owner 변경 | 200, owner_id 변경 |
| S-10 | 관리자 변경 거절, 중복 요청 | 200 / 400 |
| S-11 | 초대 목록 조회 (초대 + 관리자 변경 요청) | `pending_requests` 2종 |

### 2.6 워커: 생성 사가 (`tests/unit/test_vm_create_saga.py`)

| ID | 케이스 | 기대 |
|---|---|---|
| W-C1 | 정상 | 단계 cms→guac→redis→core→persisted, `inst_info`/`inst_loc` 행, VM `running`, job `succeeded`, `vm.job` running·succeeded 발행, 락 해제, 사용자 목록 캐시 삭제 |
| W-C2 | Core createVM 요청 바디가 NEW 스펙 형식 (`domName, uuid, os, hwInfo, network{ips,NetType}, users, sdnUUID, macAddr`) | FakeCore가 받은 바디 검증 |
| W-C3 | Core 400 | 재시도 없이 보상(CMS 회수·Guac 정리·Redis 삭제·예약 반환), VM `failed`, job `failed` |
| W-C4 | Core 500 + 재시도 소진 | 보상 후 failed |
| W-C5 | Core 500 + 재시도 남음 | `RetryableJobError` 발생, job `running` 유지, 체크포인트 보존 |
| W-C6 | 재실행 시 체크포인트 이후부터 (CMS 재호출 없음) | CMS 호출 1회 |
| W-C7 | Core 타임아웃 → `allUUIDStatusList`에 UUID 있음 | 성공으로 진행 |
| W-C8 | Core 409 (이미 존재) | 성공으로 진행 |
| W-C9 | 이미 `succeeded`인 작업 재전달 | 아무 것도 하지 않음 (멱등) |
| W-C10 | 신규 서브넷: `last_subnet` 다음 값 계산·저장, CMS 실패 시 원복 | 단위 (`SubnetAllocator`) |

### 2.7 워커: 시작·정지·삭제 (`tests/unit/test_vm_power_delete.py`)

| ID | 케이스 | 기대 |
|---|---|---|
| W-P1 | bootVM 200 | job succeeded, VM `running` |
| W-P2 | bootVM 500 + statusVM currentState=1 | 성공 처리 |
| W-P3 | bootVM 500 + currentState=5 | 재시도 → 소진 시 failed |
| W-P4 | forceShutDownVM 500 `failed in Deleting domain` + currentState=5 | 성공, VM `stopped` |
| W-P5 | Core 연결 실패 | 재시도 신호 |
| W-D1 | deleteVM 200 | CMS 회수, `inst_info/inst_loc` 삭제, Guac 정리, Redis 삭제, 예약 반환, VM `deleted`, job succeeded |
| W-D2 | deleteVM 500 `Domain Not Found` | 성공과 동일 |
| W-D3 | deleteVM 500 기타 + 소진 | VM `failed`, 정리 단계 실행 안 함 |
| W-D4 | 삭제 후 `reserved_*`가 0으로 복귀 | |

### 2.8 Core 콜백·hook (`tests/api/test_internal.py`)

| ID | 케이스 | 기대 |
|---|---|---|
| I-01 | `/internal/core-events` 새 이벤트 | Redis status=`started begin`, time=ts, owner·공유자 채널에 `vm.status` |
| I-02 | 더 오래된 ts | `ignored`, 값 유지 |
| I-03 | 키 없는 VM의 prepare 이벤트 | upsert |
| I-04 | 토큰 불일치 | 401 |
| I-05 | `/vm/redis` `{UUID, status}` (기존 hook) | 상태 갱신, 알 수 없는 문자열은 `unknown` |
| I-06 | `/vm/redis` createVM 실패 콜백 | job failed, VM failed, `vm.compensate_create` 디스패치, `vm.job failed` 발행 |
| I-07 | `/vm/redis` bootVM 실패 콜백 | start job failed, VM state 유지 |
| I-08 | `/vm/redis` 잘못된 바디 | 400 |

### 2.9 Core 클라이언트 (`tests/unit/test_core_client.py`)

| ID | 케이스 | 기대 |
|---|---|---|
| K-01 | 각 메서드가 NEW 경로·메서드·바디로 호출 (`/createVM`, `/bootVM`, `/forceShutDownVM`, `/deleteVM`, `/statusVM`, `/statusHost`, `/vmAllInfo`, `/allUUIDs`, `/allUUIDStatusList`, `/metrics`) | MockTransport로 요청 검증 |
| K-02 | GET도 JSON 바디 전송 | |
| K-03 | 400 → `CoreBadRequestError`, 409 → `CoreConflictError`, 500 → `CoreOperationError(error_type, debug)` | |
| K-04 | 연결 실패/타임아웃 → `CoreUnavailableError` | |
| K-05 | `allUUIDStatusList` 다양한 응답 형식(`information` 리스트/딕트) 파싱 | |

### 2.10 유지보수 작업 (`tests/unit/test_maintenance.py`)

| ID | 케이스 | 기대 |
|---|---|---|
| M-01 | sync_core 성공 | `total_vcpu`=vcpu_status.total, mem/disk total_gb, alive, fail_count=0 |
| M-02 | sync_core 3회 연속 실패 | `is_alive=false` |
| M-03 | sync_vm_states: Core 상태와 Redis 불일치 | Redis 갱신 (running → `started begin`, shutoff → `stopped end`) |
| M-04 | reap_jobs: queued 1분 초과, 재enqueue 이력 없음 | 재디스패치, `attempts` 표시 |
| M-05 | reap_jobs: 이미 1회 재enqueue | failed + 이벤트 (create면 예약 반환) |

### 2.11 SSE (`tests/unit/test_sse.py`)

| ID | 케이스 | 기대 |
|---|---|---|
| E-01 | 첫 이벤트 snapshot (VM·작업·초대 포함), `retry: 3000` | |
| E-02 | 발행된 메시지를 같은 event 이름으로 전달 | |
| E-03 | 타임아웃 시 ping | |
| E-04 | 쿠키 없음 | 401 |

### 2.12 Guacamole 호환 (`tests/unit/test_guacamole.py`)

| ID | 케이스 | 기대 |
|---|---|---|
| G-01 | 해시 = SHA256(password + HEX_UPPER(salt)) — Go 구현과 같은 고정 벡터 | |
| G-02 | 프로비저닝 → entity/user/connection/parameter/permission 행 생성, 반환 비밀번호 12자 | SQLite |
| G-03 | cleanup → entity·connection 삭제, 없으면 no-op | |

### 2.13 Celery 배선 (`tests/unit/test_celery_wiring.py`)

| ID | 케이스 | 기대 |
|---|---|---|
| R-01 | `CeleryJobDispatcher`가 op별 태스크 이름·큐·`task_id=job_id`·`expires`로 `send_task` | |
| R-02 | beat 스케줄에 Core마다 sync_core(30s)·sync_vm_states(60s), reap_jobs(60s) | |
| R-03 | Celery 설정 `acks_late`, `reject_on_worker_lost`, `prefetch=1`, `visibility_timeout=3600`, 결과 백엔드 없음 | |

### 2.14 Core 수명주기 (`tests/unit/test_core_lifecycle.py`, `tests/api/test_core_admin.py`, `tests/unit/test_cli.py`)

케이스 CL-01 ~ CL-16, R-02', R-04 는 [07-core-lifecycle.md](./07-core-lifecycle.md) 7장 표에 있습니다 (2026-12-05 추가, 24개).

## 3. 실행

```bash
uv sync                       # dev 그룹 포함 설치
uv run pytest -q              # 전체
uv run pytest tests/unit -q   # 단위만
docker compose -f docker-compose.yml -f docker-compose.test.yml run --rm test   # 컨테이너 안에서
```

## 4. E2E (배포 검증)

`e2e/run_e2e.py` — 실제 MySQL 8·Redis 7·Celery 워커/beat + 가짜 Core/CMS/Guacamole(`e2e/mock_infra.py`).

가입 → 로그인 → 생성 202 → 작업 succeeded → hook 이벤트가 api-internal을 거쳐 `started begin` 반영 → CMS IP 확인 → 정지 → 시작 → 콘솔 URL → 목록 → 삭제 202 → succeeded → 목록에서 사라짐 (15단계).

## 5. 결과 (2026-11-23)

- `pytest`: **116 passed** (2026-12-05 Core 수명주기 추가 후 **140 passed**)
- `docker build --target test`: 통과
- E2E: 15단계 모두 PASS, 종료 후 `core_hosts.reserved_*` 0, Guacamole·inst_info 행 0 확인
