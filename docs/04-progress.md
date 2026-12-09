# 04. 개발 진행 기록

> 작업일: 2026-11-23 · 브랜치 기준: WEB-BE `finish_shared_user_feature` (`fad3d16`), KWS_Control `staging` (`c1c5385`), KWS_Core `main`
> 저장 위치: 프로젝트 공유 폴더 `unified_back/` (대상 저장소 `easy-cloud-Knet/unified_back` 접근 권한이 생기면 PR로 옮김)

## 0. 결과 요약

| 항목 | 결과 |
|---|---|
| 단위·API 테스트 | **150개 통과** (`uv run pytest`, 약 60초 — 대부분 bcrypt 해시 시간) |
| Docker 이미지 | `docker build --target test` 성공 (빌드 중 컨테이너 안에서 140개 통과) |
| E2E | `docker compose` 로 **실제 MySQL 8 · Redis 7 · Celery 워커·beat** + 가짜 Core/CMS/Guacamole 기동 → 27단계 시나리오 통과 (Core 연결 → VM 수명주기 → Core 장애·재연결 → Core 삭제) |
| 코드 규모 | `app/` 약 4,200줄 (Python), 커밋 3개 (Red → Green → 배포) |

## 1. 진행 순서 (TDD)

| 단계 | 커밋 | 내용 |
|---|---|---|
| 1. 분석 | — | 최신 브랜치 확인: WEB-BE는 `finish_shared_user_feature`가 `dev`를 포함한 최신(05-29). Control은 `staging`(07-17). Core `main`은 아직 옛 경로(`/BOOTVM` 등)라 **사용자 제공 NEW Core-Back API 이미지의 경로를 사용** |
| 2. 명세 | `4128635` | [01-api-spec.md](./01-api-spec.md), [02-architecture.md](./02-architecture.md), [03-test-design.md](./03-test-design.md) 작성 |
| 3. Red | `4128635` | 테스트 더블(`tests/fakes.py`)과 테스트 13개 파일 작성. 실행 시 `ModuleNotFoundError: app.config` 로 전부 실패 확인 |
| 4. Green | `f771889` | 계층별 구현 → 실패 3건 수정 후 전부 통과 (아래 2장) |
| 5. 배포 | `d7e7c13` | Dockerfile(멀티 스테이지, 테스트 타깃), compose(운영/로컬/E2E), SQL 마이그레이션, 새 qemu hook 스크립트, E2E 시나리오 |
| 6. 공유 문서 | `662014b`, `a90f062` | [05-fe-migration-guide.md](./05-fe-migration-guide.md) (FE 수정 가이드), [06-system-diagrams.md](./06-system-diagrams.md) (토폴로지·시퀀스). 그리면서 찾은 hook 버그 수정: `curl -f`로 HTTP 오류도 spool 재전송 |
| 7. uv 전환 | `a139912` | `requirements*.txt` 삭제 → `pyproject.toml` + `uv.lock` (`uv add`로 같은 버전 고정, 테스트 도구는 `uv add --dev`). Dockerfile은 `uv sync --frozen --no-dev`로 런타임만 설치, 테스트 타깃은 dev 그룹 포함. 빌드 CA 시크릿 이름 `pip_ca` → `build_ca`. 전환 후 116개 테스트, `docker build --target test`, E2E 15단계 모두 다시 통과 |
| 8. Core 수명주기 | `3b65240`(Red), `ba94b2b` | 2026-12 회의 결정 반영: Core 연결 API·가입 토큰·`join-info`, Core 끊김 시 VM `disconnected` + 관리자 알림, 재연결 판정(machine_id + 잃어버린 VM 대조), Core 삭제 요청과 관리자 결정(`delete_vms`/`migrate`=501), 관리자 API. Core 목록을 DB로 옮겨 Celery 큐·beat를 동적으로 바꿈 (`worker-cores`). 자세히: [07-core-lifecycle.md](./07-core-lifecycle.md). 140개 테스트, E2E 27단계 통과 |
| 9. 배포 자동화 | (이 커밋 묶음) | GitHub Actions CI(호스트 러너) + self-hosted runner 배포(`scripts/deploy.sh`: 테스트 이미지 → 배포 → 헬스체크 → 자동 롤백). api-internal `/healthz` 인증 버그 수정. [08-deployment.md](./08-deployment.md) |
| 10. 환경 변수 관리 | (이 커밋) | 환경 변수를 GitHub Environment secrets/variables 에 하나씩 관리. 목록 원천 `deploy/env.toml`, `scripts/envctl.py`(list/report/render/example), Env check 워크플로, `scripts/env-status.sh`. 테스트 150개 |

## 2. Green 단계에서 고친 것

| 실패 테스트 | 원인 | 조치 |
|---|---|---|
| I-07 boot 실패 콜백 | 워커가 boot 200을 받고 VM을 `running`으로 바꾼 뒤 콜백이 실패를 알림 | 콜백 실패 시 VM 상태를 작업별로 되돌림 (시작 실패 → `stopped`, 정지 실패 → `running`, 생성·삭제 실패 → `failed`) |
| 토큰 관련 다수 (401) | `python-jose`가 만료를 실제 시각으로 검사해 고정 시계 테스트와 어긋남 | `TokenService`가 주입된 `Clock`으로 만료를 직접 검사 |
| E-02 SSE | 구독 확인 메시지를 건너뛰면 `get_message`가 바로 `None`을 돌려줘 **첫 메시지 대신 ping이 나감** (실제 redis-py도 같음) | ping 간격 안에서 실제 메시지가 올 때까지 남은 시간만큼 다시 기다리도록 수정 |

## 3. 구조 요약

```
api(router) → service → repository(UnitOfWork) / client(ABC) / infra(ABC)
                     ↘ JobDispatcher → Celery → JobRunner(템플릿 메서드) → 핸들러
```

- **조립 지점 하나**: `app/container.py`의 `Container`. 테스트는 생성자에 가짜 객체를 넣는다.
- **외부 경계마다 추상 클래스**: `CoreGateway`, `CmsGateway`, `GuacamoleProvisioner`, `GuacamoleTokenIssuer`, `VmStateStore`, `EventPublisher`, `JobDispatcher`, `DistributedLock`, `EmailSender`, `SshKeyGenerator`, `Clock`.
- **워커 핸들러**: `JobRunner`가 "작업 로드 → 종료 상태면 skip → VM 락 → running 발행 → `execute()` → 성공/실패 확정 → 이벤트 1회 → 락 해제"를 고정하고, `VmCreateSaga`·`VmPowerHandler`·`VmDeleteHandler`는 `execute()`와 훅만 구현.
- **생성 Saga**: `CmsStep → GuacamoleStep → RedisStep → CoreStep → PersistStep`. 단계마다 `vm_jobs.checkpoint`에 기록해 재시도 시 이어서 실행하고(CMS 재호출 없음), 실패하면 역순 `undo()`.
- **Celery 태스크는 얇은 어댑터** (`app/workers/tasks.py`): 재시도 횟수로 `final_attempt`만 계산해 핸들러에 넘긴다.

## 4. 기존 코드 대비 바뀐 동작 (FE 영향 포함)

| 항목 | 이전 (WEB-BE + Control) | 통합 서버 |
|---|---|---|
| VM 생성·시작·정지·삭제 | 동기, 실패해도 `200` | **202 + job_id**, 결과는 SSE `vm.job` 또는 `GET /api/jobs/{id}` |
| 자원 부족 | Control 실패를 FE가 `200`으로 받음 | **409 `no capacity`** (유령 VM 없음) |
| 같은 VM 동시 명령 | 막지 않음 | **409 `job in progress`** + 워커 Redis 락 |
| `/state`·`/status`·`/connect` 권한 | 검사 없음 | owner 또는 accepted 공유자만 (**403**) |
| 삭제 | DB 행 먼저 삭제, Core 실패 무시 | `deleting` → Core 삭제 확인 후 정리·자원 반환 → `deleted`. 실패 시 `failed`, 재삭제 가능 |
| 자원 관리 | Control 메모리, 동시 요청 경쟁 | `core_hosts` 행 잠금 예약, beat가 30초마다 실제 용량 갱신 (CPU 9999 하드코딩 제거) |
| SSE | 초대 전용 `/shared-users/invitations/stream` | `/api/events/stream` 하나 (기존 경로는 별칭으로 유지), snapshot에 VM·작업 포함 |
| hook 상태 | 항상 `unknown` 저장 문제 | 새 hook(`scripts/kws-qemu-hook.sh`)이 event+sub+ts 전송, 오래된 이벤트 무시, spool 재전송 |

FE는 VM 명령 응답을 202로 처리하고 `state`(`creating`/`deleting`/`failed`)를 표시하도록 바꿔야 합니다.

## 5. 확인이 필요한 사항 (Core 팀 / 운영)

| # | 내용 | 현재 구현의 가정 |
|---|---|---|
| 1 | NEW 스펙 `CALLBACK POST /vm/redis`의 **바디 필드 이름**이 이미지에 없음 | `{uuid, operation, code, errorType, message}` (키 대소문자·`error type` 표기 모두 허용). 기존 hook 형식 `{UUID, status}`도 받음 |
| 2 | `/allUUIDStatusList` 응답 형식 | `information`이 `[{UUID, currentState}]` 또는 `{uuid: state}` 둘 다 파싱 |
| 3 | createVM이 200을 준 뒤 비동기로 실패할 수 있는지 (콜백 표의 의미) | 그렇다고 보고, 콜백 수신 시 작업을 `failed`로 바꾸고 보상 작업(`vm.compensate_create`)을 큐에 넣음 |
| 4 | Core `main`의 실제 경로는 아직 옛 이름 (`/BOOTVM`, `/DeleteVM` …) | NEW 이름만 구현. Core 배포 전에 붙이면 404가 남 |
| 5 | 기존 VM 이관 | `sql/001_unified_backend.sql`의 주석 SQL로 `core_id`·예약량 채우기 |
| 6 | 서브넷 정책 | Control처럼 **VM마다 새 서브넷**(`New`)만 구현. 기존 서브넷에 추가(`Add`)는 FE 요구가 생기면 추가 |
| 7 | 관리자 판별 (회의 미결) | `.env` `ADMIN_EMAILS`. 역할 관리가 필요하면 `users.role` 컬럼으로 |
| 8 | Core 설치 스크립트에 연결 단계 추가 (Core 팀) | `scripts/kws-core-connect.sh --install` + `kws-core-connect.service`(부팅 시 재연결) + `kws-core-decommission.sh` 를 Core 설치·삭제 과정에 넣어야 함 |
| 9 | 네트워크만 끊겼다 복구된 Core (회의 미결) | Core가 connect 를 다시 부르지 않아도, 상태 확인이 다시 성공하면 같은 VM 대조로 자동 재연결 |

## 6. 실행 방법

```bash
# 테스트
uv sync && uv run pytest

# 컨테이너 안에서 테스트
docker build --target test .

# 운영: .env 작성 후
docker compose up -d --build              # redis, api, api-internal, worker-cores, worker-maint, beat
docker compose run --rm api join-info     # Core 설치 때 입력할 접속 URL·가입 토큰

# 로컬 전체 (MySQL 포함)
docker compose --profile local up -d --build

# E2E (가짜 Core/CMS/Guacamole)
docker compose -p doddle-e2e --env-file e2e/e2e.env -f docker-compose.yml -f docker-compose.e2e.yml --profile local up -d --build
python e2e/run_e2e.py
```

운영 DB에는 `sql/001_unified_backend.sql`, `sql/002_core_lifecycle.sql`을 차례로 한 번씩 적용합니다. Core 호스트에서는 `scripts/kws-core-connect.sh --install`이 백에 연결하고 `/etc/kws/hook.env`(`KWS_EVENTS_URL`, `KWS_CORE_TOKEN`, `CORE_ID`)를 만듭니다. `scripts/kws-qemu-hook.sh`는 `/etc/libvirt/hooks/qemu`로 둡니다.

## 7. 다음 작업 후보

- 스냅샷(`snapshot` 큐) — Core 연동 사양 확정 후
- `running` 상태로 `time_limit`을 넘긴 작업을 Core 실제 상태로 판정하는 reaper 확장
- FE: 202 / SSE `vm.job` 처리, `disconnected` 표시, 관리자 페이지 ([05-fe-migration-guide.md](./05-fe-migration-guide.md) 7장)
- 마이그레이션(`migrate` 결정) — snapshot 구현 후
- 대상 저장소 접근 권한이 생기면 PR + CI(테스트 이미지 빌드)
