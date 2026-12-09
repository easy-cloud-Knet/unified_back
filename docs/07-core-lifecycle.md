# 07. Core 수명주기: 연결 · 끊김 · 재연결 · 삭제

> 작성일: 2026-12-05 · 근거: 2026-12 회의 메모 (Core·Control 초기 연결, Core off→on, Core 삭제)
> 단계: TDD 1단계 (명세·테스트 설계) → 구현 → 검증. 결과는 맨 아래 8장.

## 0. 회의 결정 → 구현 대응

| # | 회의 내용 | 구현 |
|---|---|---|
| 1 | 백 설치 시 Core가 요청을 보낼 API 주소를 돌려주고, Core 설치 때 그 주소를 입력, 설치 마지막에 백에 connection 성립 API 요청 (**확정**) | 백: `entrypoint.sh join-info`가 **접속 URL과 가입 토큰**을 출력. Core: `scripts/kws-core-connect.sh`가 설치 마지막(그리고 부팅 때마다) `POST /internal/cores/connect` 호출. 응답의 `core_id`, Core 전용 토큰으로 hook 설정 파일을 씀 |
| 2-용준 | Core가 켜지면 설치 때와 같은 API를 호출 → 백 DB에서 이미 연결됐던 Core인지, 그 Core의 VM이 우리가 잃어버린 VM인지 확인 → 맞으면 그대로 연결, 아니면 신규 | 같은 `connect` API. `machine_id`(없으면 주소)로 기존 Core를 찾고, Core가 가진 VM 목록과 우리가 잃어버린 VM 목록이 **겹치면 재연결**, 안 겹치면 **새 Core로 등록** (4장) |
| 2-천수 | Core가 꺼지면 백은 그 Core의 VM을 전부 "꺼짐(켤 수 없음)"으로 전환하고 관리자에게 알림. VM의 꺼짐을 "꺼짐"과 "연결끊김"으로 구분 | VM 상태 **`disconnected`** 추가 (`stopped`와 별개). 시작·정지·삭제·콘솔 요청은 409. 관리자에게 메일 + SSE `core.alert` |
| 2 | snapshot 미구현이라 연결 끊김 시 다른 Core로 마이그레이션은 고려하지 않음 | 자동 이전 없음. 끊긴 VM은 Core가 돌아올 때까지 `disconnected` |
| 3-천수 | Core 삭제 시 컨트롤에 삭제를 요청하는 API를 만들어 Core 삭제 과정에서 자동 전송하거나 유저가 전송. 관리자에게 그 Core의 VM을 삭제할지 마이그레이션할지 질의 | Core용 `POST /internal/cores/decommission`(Core 토큰), 관리자용 `POST /api/admin/cores/{id}/decommission`. 요청이 오면 Core를 `decommissioning`으로 두고 관리자에게 질의 알림. 관리자가 `decision`으로 `delete_vms` 또는 `migrate` 선택. **`migrate`는 snapshot 미구현이라 501** |
| 3 | 관리자용 GUI 페이지? 코어 관리 등 | GUI에 필요한 **관리자 API**(`/api/admin/*`)와 `GET /api/users/me`(`is_admin`)를 제공. 화면은 FE 작업으로 [05-fe-migration-guide.md](./05-fe-migration-guide.md) 7장에 명세 |

회의에서 정하지 않아 이 구현에서 정한 것 (검토 필요):

- **관리자 판별**: `.env`의 `ADMIN_EMAILS`(쉼표 구분)에 있는 사용자. DB 스키마 변경 없이 시작하고, 역할 관리가 필요해지면 `users.role` 컬럼으로 옮깁니다.
- **네트워크만 끊겼다 돌아온 경우**: Core가 재부팅되지 않으면 `connect`를 다시 부르지 않으므로, beat의 상태 확인이 다시 성공하면 **같은 재연결 판정(VM 목록 대조)** 을 거쳐 자동 복구합니다.
- **Core 삭제 확정**: Core가 스스로 요청해도 관리자 결정 전에는 아무것도 지우지 않습니다.

## 1. Core 상태 (`core_hosts.status`)

```mermaid
stateDiagram-v2
    [*] --> active: connect (신규)
    active --> disconnected: 상태 확인 3회 연속 실패
    disconnected --> active: connect 또는 상태 확인 성공 + VM 대조 일치
    disconnected --> disconnected: VM 대조 불일치 (새 Core로 따로 등록)
    active --> decommissioning: 삭제 요청 (Core 또는 관리자)
    disconnected --> decommissioning: 삭제 요청 (관리자)
    decommissioning --> active: 관리자 취소 (Core 응답 시)
    decommissioning --> disconnected: 관리자 취소 (Core 무응답 시)
    decommissioning --> removed: delete_vms 결정 후 VM 정리 완료
    removed --> [*]
```

| status | 새 VM 배치 | 기존 VM 명령 | beat 상태 확인 |
|---|---|---|---|
| `active` | O (`is_alive`일 때) | O | O |
| `disconnected` | X | 409 `core disconnected` | O (복구 감지) |
| `decommissioning` | X | 409 `core is being removed` | O |
| `removed` | X | - | X |

## 2. VM 상태 추가: `disconnected`

```mermaid
stateDiagram-v2
    running --> disconnected: Core 끊김
    stopped --> disconnected: Core 끊김
    disconnected --> running: 재연결, Core에서 실행 중
    disconnected --> stopped: 재연결, Core에서 꺼짐
    disconnected --> failed: 재연결했는데 Core에 VM 없음
    disconnected --> deleting: Core 삭제 결정 delete_vms
```

- `creating`, `deleting` 중인 VM은 바꾸지 않습니다 (작업이 재시도 후 실패로 끝남).
- 바뀔 때마다 구성원에게 SSE **`vm.state`** `{vm_uuid, state, reason}` 를 보냅니다.

## 3. 초기 연결 (회의 1번)

### 3.1 백 설치 시 접속 정보 출력

```bash
docker compose run --rm api join-info
# CORE_JOIN_URL=http://10.0.0.2:8001/internal/cores/connect
# CORE_JOIN_TOKEN=7f3c...
```

- `.env`: `INTERNAL_PUBLIC_URL`(Core가 접근할 api-internal 주소), `CORE_JOIN_TOKEN`(가입 토큰, `openssl rand -hex 32`).
- 관리자 API `GET /api/admin/cores/join-info`로도 같은 값을 봅니다 (GUI에서 복사).

### 3.2 `POST /internal/cores/connect` (api-internal)

| 항목 | 값 |
|---|---|
| 인증 | 헤더 `X-Join-Token: <CORE_JOIN_TOKEN>` (틀리면 401, 서버에 미설정이면 503) |
| 요청 | `{"machine_id": "4f1c...", "address": "10.0.0.5:8080", "hostname": "core-a", "vms": ["uuid", ...]}` — `machine_id`는 `/etc/machine-id`, `address`는 Core API 주소. `vms`를 빼면 백이 Core의 `/allUUIDStatusList`를 호출 |
| 200 | `{"core_id": "core3", "core_token": "...", "result": "new" \| "reconnected" \| "adopted", "events_url": ".../internal/core-events", "callback_url": ".../vm/redis", "restored": [...], "missing": [...], "unknown": [...]}` |

- `core_token`은 연결할 때마다 새로 발급합니다. Core는 받은 값으로 `/etc/kws/hook.env`(`KWS_CORE_TOKEN`, `CORE_ID`, `KWS_EVENTS_URL`)를 덮어씁니다. 백은 SHA-256 해시만 저장합니다.
- `adopted`: `CORES` 환경 변수로 미리 등록됐던 Core(`machine_id` 없음)를 **같은 주소**로 찾아 이어받은 경우.
- 연결이 끝나면 Celery 큐 `core.<id>` 소비를 워커에 알리고(4.3), 용량을 바로 읽어 옵니다.

### 3.3 Core 토큰 인증 (hook·콜백·삭제 요청)

`X-Core-Token`이 ① 어떤 Core의 발급 토큰과 같으면 그 Core로 인증, ② 기존 공용 `CORE_EVENT_TOKEN`과 같으면 Core를 특정하지 않고 인증(이행 기간 호환). 삭제 요청은 Core를 특정해야 하므로 ①만 허용합니다.

## 4. 끊김과 재연결 (회의 2번)

### 4.1 끊김 판정

beat `maint.sync_core`(30초)가 `statusHost`를 3회 연속 실패하면 `CoreLifecycleService.mark_disconnected`:

1. Core `status=disconnected`, `is_alive=false`, `disconnected_at` 기록
2. 그 Core의 `running`/`stopped` VM → `disconnected`, 각 구성원에게 `vm.state`
3. 관리자에게 메일 + SSE `core.alert` `{kind: "disconnected", core_id, vm_count}`

### 4.2 재연결 판정 (용준 안)

```
lost   = DB에서 이 Core에 속한, 삭제되지 않은 VM 중 disconnected 인 것
actual = Core가 보고한 VM 목록
같은 Core로 본다  ⇔  lost 가 비어 있음  또는  lost ∩ actual 이 비어 있지 않음
```

- **재연결**: lost 중 actual에 있는 VM → Core 실제 전원 상태에 따라 `running`/`stopped` (Redis `status`도 맞춤). actual에 없는 VM → `failed` (`error="not found on core after reconnect"`). actual에만 있는 VM은 `unknown`으로 응답·관리자 알림 (자동 삭제하지 않음).
- **불일치 → 신규**: 새 `core_id`로 등록하고, 기존 Core는 `disconnected`로 남기며 `machine_id`를 비웁니다. 관리자에게 `core.alert {kind: "replaced"}` — 기존 Core는 관리자가 삭제 처리.
- 상태 확인(heartbeat)이 다시 성공해 감지한 경우도 같은 판정을 씁니다. 불일치면 연결하지 않고 `disconnected` 유지 + 알림 (`kind: "mismatch"`).

### 4.3 동적 Core와 Celery 큐

Core가 런타임에 늘어나므로 `CORES` 환경 변수 대신 DB(`core_hosts`)가 Core 목록의 원천입니다.

- `worker-cores` (기본): 큐를 고정하지 않고 시작. 시작 시 DB의 활성 Core 큐를 구독하고, 새 Core가 연결되면 api-internal이 `add_consumer("core.<id>")`를 브로드캐스트. beat `maint.ensure_core_queues`(60초)가 빠진 구독을 다시 맞춥니다. Core 큐는 그대로 분리되어 있어 한 Core가 느려도 다른 Core 작업은 막히지 않습니다.
- `worker-core <id>` (선택): 특정 Core 전용 워커가 필요할 때 기존 방식.
- beat는 Core별 고정 스케줄 대신 `maint.fanout_core_sync`(30초), `maint.fanout_vm_sync`(60초)가 DB의 Core마다 `sync_core`/`sync_vm_states`를 넣습니다.

## 5. Core 삭제 (회의 3번)

| API | 인증 | 동작 |
|---|---|---|
| `POST /internal/cores/decommission` `{reason?}` | Core 토큰 | Core 삭제 스크립트가 자동 전송 |
| `POST /api/admin/cores/{core_id}/decommission` `{reason?}` | 관리자 | 관리자가 직접 요청 |
| `POST /api/admin/cores/{core_id}/decommission/decision` `{action}` | 관리자 | `delete_vms` → 202 `{deleting: [...], skipped: [...]}` / `migrate` → **501** |
| `DELETE /api/admin/cores/{core_id}/decommission` | 관리자 | 요청 취소 |

- 요청: Core `decommissioning`, 새 배치 중지, 관리자에게 `core.alert {kind: "decommission_requested", core_id, vm_count, requested_by}` + 메일 ("VM을 삭제할지 마이그레이션할지 선택").
- `delete_vms`: 진행 중 작업이 없는 VM마다 삭제 작업을 만듭니다 (owner 확인 생략, 요청자=관리자). 진행 중 작업이 있는 VM은 `skipped`로 돌려주고 나중에 다시 결정하면 됩니다. VM이 0개면 바로 `removed`.
- 삭제 핸들러: Core가 `decommissioning`이고 Core에 닿지 않으면 Core 호출을 건너뛰고 백 쪽 자원(CMS·Guacamole·Redis·core_base)만 정리합니다. 마지막 VM이 지워지면 Core를 `removed`로 바꾸고 토큰을 지우며 관리자에게 `core.alert {kind: "removed"}`.
- `migrate`: `501 VM migration is not supported yet (snapshot not implemented)`. 요청은 `decommissioning`으로 남습니다.

## 6. 관리자 API (GUI용)

| API | 응답 |
|---|---|
| `GET /api/users/me` | `{id, username, email, is_admin}` |
| `GET /api/admin/cores` | `[{core_id, idx, hostname, address, status, is_alive, fail_count, last_seen_at, disconnected_at, capacity: {total, reserved}, vm_counts: {running: n, ...}, decommission: {requested_at, requested_by, reason} \| null}]` |
| `GET /api/admin/cores/join-info` | `{join_url, join_token}` |
| 5장의 삭제 API 3개 | |

관리자가 아니면 403 `Admin only`. 관리자 SSE 이벤트 `core.alert` `{kind, core_id, message, vm_count?, at}`, `kind`: `connected`, `reconnected`, `disconnected`, `mismatch`, `replaced`, `decommission_requested`, `removed`.

## 7. 테스트 설계 (`tests/unit/test_core_lifecycle.py`, `tests/api/test_core_admin.py`)

| ID | 케이스 | 기대 |
|---|---|---|
| CL-01 | 가입 토큰 없음/틀림 | 401, 서버에 `CORE_JOIN_TOKEN` 미설정이면 503 |
| CL-02 | 처음 보는 machine_id | `new`, 새 core_id·idx, 토큰 해시 저장, 큐 구독 요청, 관리자 `core.alert connected` |
| CL-03 | `CORES`로 등록된 Core와 같은 주소 | `adopted`, 같은 core_id에 machine_id 기록 |
| CL-04 | 발급 토큰으로 hook 이벤트 | 200. 다른 토큰 401. 공용 토큰 호환 |
| CL-05 | 상태 확인 3회 실패 | Core `disconnected`, running/stopped VM → `disconnected`, creating VM 유지, `vm.state` 발행, 관리자 메일·`core.alert` |
| CL-06 | disconnected VM 시작·삭제·콘솔 | 409 `core disconnected` / 콘솔 409 |
| CL-07 | 재연결: Core가 lost VM 일부 보고 | `reconnected`, 보고된 VM은 실제 상태로, 없는 VM `failed`, Core에만 있는 VM `unknown` |
| CL-08 | 재연결: lost 있음 + 겹침 없음 | `new`(다른 core_id), 기존 Core `disconnected` 유지·machine_id 비움, `core.alert replaced` |
| CL-09 | heartbeat로 복구 감지 | 일치하면 자동 재연결, 불일치면 `mismatch` 알림 후 유지 |
| CL-10 | Core 토큰으로 삭제 요청 | `decommissioning`, 배치 제외, 관리자 알림. 공용 토큰만이면 401 |
| CL-11 | 관리자 결정 `delete_vms` | VM마다 delete 작업 디스패치, 진행 중 VM은 skipped |
| CL-12 | 결정 `migrate` | 501, 상태 유지 |
| CL-13 | 삭제 중 Core 무응답에서 VM 삭제 | Core 호출 건너뛰고 정리, 마지막 VM 후 Core `removed` |
| CL-14 | 비관리자 관리자 API | 403. `/api/users/me`의 `is_admin` |
| CL-15 | 삭제 요청 취소 | Core 응답하면 `active`, 아니면 `disconnected` |
| CL-16 | `GET /api/admin/cores` | 상태·용량·VM 수 집계 |
| R-02' | beat 스케줄 | 고정 Core 항목 없이 fanout·ensure_core_queues·reap_jobs |
| R-04 | fanout | DB의 removed 아닌 Core마다 sync_core 전송 |

## 8. 결과 (2026-12-05)

| 단계 | 커밋 | 결과 |
|---|---|---|
| 명세·테스트 (Red) | `3b65240` | 이 문서 + 테스트 24개. 실행 시 `ModuleNotFoundError: app.workers.queues` 로 실패 확인 |
| 구현 (Green) | `ba94b2b` | 새 테스트 24개 첫 실행에 통과, 기존 116개 포함 **140개 통과** |
| Docker | | `docker build --target test` 통과, `docker run ... join-info` 출력 확인 |
| E2E | | 실제 MySQL·Redis·Celery + 가짜 Core. **27단계 통과**: 가짜 Core가 기동 시 connect 로 등록(`core1`) → VM 생성·정지·시작·콘솔·삭제 → Core 응답 중단 → VM `disconnected`, 명령 409, 관리자 화면 `disconnected` → Core 재부팅(connect 재호출) → `reconnected`, VM `running` 복구 → Core가 삭제 요청 → `migrate` 501 → `delete_vms` → VM 삭제 → Core `removed` |

구현 위치: `app/services/core_lifecycle.py` (`CoreLifecycleService`, `ReconnectPolicy`, `CoreTokenAuthenticator`, `CoreAdminService`), `app/services/admin.py` (`AdminDirectory`, `AdminNotifier`), `app/workers/queues.py`, `app/workers/maintenance_fanout.py`, `app/api/routers/admin.py`, `app/api/routers/internal.py`, `app/cli.py`, `scripts/kws-core-*.sh`, `sql/002_core_lifecycle.sql`.
