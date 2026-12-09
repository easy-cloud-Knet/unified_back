# 01. API 명세 (Unified Back)

> 작성일: 2026-11-23 · 단계: **TDD 1단계 (구현 전 명세)**
> 기준: WEB-BE `finish_shared_user_feature` (`fad3d16`, `dev`를 포함), KWS_Control `staging` (`c1c5385`),
> 설계: [`celery-worker-design.md`](../../docs/celery-worker-design.md), Core 연동: **NEW Core - Back API** (사용자 제공 이미지)

이 문서는 통합 서버가 **바깥에 제공하는 API**(FE, Core hook/callback)와 **Core에 호출하는 API**를 정의합니다.
테스트는 이 문서의 표를 그대로 케이스로 옮깁니다 ([03-test-design.md](./03-test-design.md)).

---

## 0. 프로세스와 포트

| 프로세스 | 앱 | 포트 | 노출 | 역할 |
|---|---|---|---|---|
| `api` | `app.main:app` | 8000 | 외부 (FE) | 사용자·VM·공유·SSE |
| `api-internal` | `app.internal_main:app` | 8001 | 내부망만 | Core hook / Core 콜백 수신 |
| `worker-core-<id>` | `celery -A app.workers.celery_app` | — | — | `core.<id>` 큐 (VM 생성·삭제·시작·정지) |
| `worker-maint` | 〃 | — | — | `maintenance` 큐 (sync_core, sync_vm_states, reap_jobs) |
| `beat` | 〃 | — | — | 주기 작업 생산 (정확히 1개) |

## 1. 공통 규칙

- 인증: `Authorization: Bearer <access_token>` (JWT HS256, `user_id` 클레임). SSE만 쿠키 `accessToken`.
- 사용자 ID는 기존 스키마대로 **UUID 문자열(CHAR 36)** 입니다.
- 에러 응답: FastAPI 기본 형식 `{"detail": "<메시지>"}` (FE 호환을 위해 유지).
- 권한 용어
  - **owner**: `virtual_machines.owner_id == 나`
  - **member**: owner 또는 `vm_shared_users.status == accepted`
- 비동기 명령(생성·시작·정지·삭제)은 **202 Accepted + `job_id`** 를 돌려주고, 결과는 SSE `vm.job` 이벤트 또는 `GET /api/jobs/{job_id}`로 받습니다.
- VM 표시 상태(`state`): `creating | running | stopped | deleting | deleted | failed`. libvirt 런타임 상태는 `status`(hook 문자열, 예: `started begin`).

---

## 2. 사용자 API — `/api/users` (WEB-BE와 동일한 계약)

| 메서드 | 경로 | 바디/파라미터 | 성공 | 실패 |
|---|---|---|---|---|
| POST | `/token` | form `username`(=이메일), `password` | 200 `{access_token, token_type}` | 401 |
| POST | `/login` | `{email, password}` | 200 `{access_token, refresh_token, token_type, user{id,username,email}}` | 404 User not found, 401 Incorrect password |
| POST | `/register` | `{username, email, password}` | 200 `{msg, id}` | 400 Username or email already exists |
| POST | `/send-email` | `{email}` | 200 `{msg}` | — (SMTP 실패는 로그) |
| POST | `/verify-code` | `{email, code}` | 200 `{msg}` | 400 Invalid verification code |
| POST | `/change-password` | 인증 + `{email, code, new_password}` | 200 `{msg}` | 404, 400 |
| POST | `/reset-password` | `{email, code, new_password}` | 200 `{msg}` | 400, 404 |
| POST | `/refresh-access-token` | query `refresh_token` | 200 `{access_token, token_type}` | 401, 403 |
| POST | `/refresh-token` | query `refresh_token` | 200 `{refresh_token, token_type}` | 401, 403 |

---

## 3. VM API — `/api/vm`

### 3.1 조회

| 메서드 | 경로 | 권한 | 성공 응답 | 실패 |
|---|---|---|---|---|
| GET | `/` | 로그인 | `{instance_types:[{id,typename,vcpu,ram,dsk}], os:[{id,name}]}` | 401 |
| GET | `/status` | 로그인 | `[{vm_id, vm_name, is_owner:"admin"/"user", instance_type, os, ip, status, state, current_job_id, error, uptime}]` | 401 |
| GET | `/{vm_id}/status` | **member** | `{vm_id, vm_name, status, state, current_job_id, error, os, instance_type, resources{vcpu,ram,disk}, network{ip}, time_info{start_time, uptime}}` | 404, **403 (신규)** |
| GET | `/{vm_id}/connect` | **member** | `{url: "<GUAC_PUBLIC_URL>?token=<authToken>"}` | 404, 403, 409 (VM이 running이 아님), 502 Guacamole 오류 |

- `status` 기본값: Redis 키가 없으면 `"unknown"`.
- `uptime`: Redis `time`(마지막 상태 변경 시각)부터 현재까지, `"{D}D {H}H"`.
- 목록은 `user:{id}:vms` 30초 캐시. 작업 결과 발행 시 워커가 해당 사용자 캐시를 지웁니다.

### 3.2 명령 (Celery 경유)

| 메서드 | 경로 | 바디 | 권한 | 성공 | 실패 |
|---|---|---|---|---|---|
| POST | `/` | `{name, os_id, type_id, ip?, amount?}` | 로그인 | **202** `{msg:"VM creation accepted", vm_id, job_id, state:"creating"}` | 400 Invalid instance type / Invalid OS / name 검증, **409 no capacity** |
| PATCH | `/{vm_id}/state` | `{state: "run"\|"stop"\|"terminate"}` | run/stop: **member**, terminate: **owner** | **202** `{msg, job_id, status:"accepted"}` | 400 Invalid status, 404, 403, **409 job in progress**, 409 VM이 해당 명령을 받을 수 없는 상태 |
| DELETE | `/{vm_id}` | — | **owner** | **202** `{msg:"VM deletion accepted", job_id, state:"deleting"}` | 404, 403, 409 |
| PATCH | `/{vm_id}/name` | `{new_name}` | owner | 200 `{msg, vm_id, new_name}` | 404, 403 |

- `ip`, `amount`는 기존 FE 호환을 위해 받지만 사용하지 않습니다(IP는 CMS가 할당).
- 상태 전이 표 (api가 접수 시 검사)

| 현재 `state` | run | stop | terminate/DELETE |
|---|---|---|---|
| creating / deleting | 409 | 409 | 409 |
| running | 202 | 202 | 202 |
| stopped | 202 | 202 | 202 |
| failed | 202 | 202 | 202 |
| deleted | 404 | 404 | 404 |

### 3.3 작업 조회 — `/api/jobs`

| 메서드 | 경로 | 권한 | 성공 |
|---|---|---|---|
| GET | `/api/jobs/{job_id}` | VM member | `{job_id, vm_uuid, op, state, step, error, attempts, created_at, updated_at}` |

### 3.4 공유 사용자 / 관리자 이전 (WEB-BE 계약 유지)

| 메서드 | 경로 | 권한 | 성공 | 실패 |
|---|---|---|---|---|
| POST | `/{vm_id}/shared-users?email=` | owner | `{msg:"Invitation sent (pending)"}` 또는 `Re-invitation sent (pending)` | 404, 403, 400 (자기 자신 / 이미 초대) |
| GET | `/shared-users/invitations` | 로그인 | `{pending_requests:[...]}` | |
| PATCH | `/{vm_id}/shared-users/accept` | 초대받은 사람 | `{msg:"Invitation accepted"}` | 404, 400 (7일 만료 → rejected) |
| PATCH | `/{vm_id}/shared-users/reject` | 초대받은 사람 | `{msg:"Invitation rejected"}` | 404 |
| DELETE | `/{vm_id}/shared-users/leave` | 공유 사용자 | `{msg:"Successfully left the shared VM"}` | 404, 400 (owner) |
| DELETE | `/{vm_id}/shared-users/{user_email}` | owner | `{msg:"Shared user removed"}` | 404, 403 |
| GET | `/{vm_id}/shared-users` | member | `{admin{username,email,is_me}, shared_users[...]}` | 404, 403 |
| POST | `/{vm_id}/admin/change-request?new_admin_email=` | owner | `{msg:"Verification email sent to ..."}` | 403, 404, 400 (이미 pending) |
| POST | `/{vm_id}/admin/verify?code=` | 새 관리자 | `{msg:"Admin changed successfully"}` | 404, 400 (만료/코드), 403 |
| PATCH | `/{vm_id}/admin/reject` | 새 관리자 | `{msg:"Admin change request rejected"}` | 404, 400, 403 |
| GET | `/{vm_id}/admin/change-request` | **member** | `{vm_id, old_admin_id, new_admin_id, status, requested_at}` 또는 `{msg:"No admin change request"}` | |

### 3.5 실시간 이벤트 (SSE)

| 메서드 | 경로 | 인증 | 설명 |
|---|---|---|---|
| GET | `/api/events/stream` | 쿠키 `accessToken` | 사용자당 하나의 스트림 (`user:{id}:events`) |
| GET | `/api/vm/shared-users/invitations/stream` | 쿠키 | **호환용 별칭** (같은 스트림) |

이벤트 형식: `retry: 3000` + `id: <ms>` + `event: <name>` + `data: <json>`

| event | 발행자 | data |
|---|---|---|
| `snapshot` | SSE 핸들러 (연결 직후) | `{vms:[...], jobs:[...], pending_requests:[...]}` |
| `vm.job` | 워커 / 콜백 처리 | `{job_id, vm_uuid, op, state, step, error, at}` |
| `vm.status` | api-internal | `{vm_uuid, status, ts}` |
| `invitation` / `admin_req` | 공유 API | WEB-BE 형식 그대로 |
| `vm.state` | Core 수명주기 (끊김·재연결·Core 삭제) | `{vm_uuid, state, reason}` — [07장](./07-core-lifecycle.md) 2장 |
| `core.alert` | Core 수명주기 (관리자에게만) | `{kind, core_id, message, at, ...}` — [07장](./07-core-lifecycle.md) 6장 |
| `ping` | SSE 핸들러 (30초 무메시지) | `""` |

### 3.6 관리자 API (2026-12-05 추가)

자세한 형식은 [07-core-lifecycle.md](./07-core-lifecycle.md) 5·6장. 관리자 = `ADMIN_EMAILS`에 있는 사용자, 아니면 403 `Admin only`.

| 메서드 | 경로 | 설명 |
|---|---|---|
| GET | `/api/users/me` | `{id, username, email, is_admin}` (모든 사용자) |
| GET | `/api/admin/cores` | Core 목록 (상태·용량·VM 수·삭제 요청) |
| GET | `/api/admin/cores/join-info` | Core 설치용 `{join_url, join_token}` |
| POST | `/api/admin/cores/{core_id}/decommission` | Core 삭제 요청 → 202 |
| POST | `/api/admin/cores/{core_id}/decommission/decision` | `{action: delete_vms \| migrate}` → 202 / 501 |
| DELETE | `/api/admin/cores/{core_id}/decommission` | 삭제 요청 취소 |

VM 명령은 Core가 끊겼으면 409 `core disconnected`, 삭제 중이면 409 `core is being removed`.

### 3.7 기타

| 메서드 | 경로 | 설명 |
|---|---|---|
| GET | `/metrics` | Prometheus (요청 수·지연) |
| GET | `/healthz` | `{status:"ok"}` |

---

## 4. 내부 API — `api-internal` (포트 8001, 내부망 바인드)

공통: 헤더 `X-Core-Token: <CORE_EVENT_TOKEN>`. 토큰이 설정돼 있고 다르면 401.

### 4.1 `POST /internal/core-events` — 새 hook 형식

```json
{"uuid": "6f1c...", "event": "started", "sub": "begin", "ts": 1763791380, "core_id": "core1"}
```

- `status = event + " " + sub`. `restore`는 기존 오타(`restort begin`)로 맞추지 않고 `restore begin`으로 저장.
- `ts`가 저장된 `time` 이하이면 무시 (멱등·순서 보장). 키가 없으면 새로 만듦(upsert).
- 처리 후 VM owner + accepted 공유자에게 `vm.status` 발행.
- 응답 200 `{"result": "updated"|"ignored"}`; 400 바디 오류.

### 4.2 `POST /vm/redis` — **NEW Core 콜백** (이미지의 `CALLBACK POST /vm/redis`)

두 가지 페이로드를 받습니다.

**(a) 상태 통보 (기존 hook 호환)**

```json
{"UUID": "6f1c...", "status": "started begin"}
```

알 수 없는 상태 문자열은 `unknown`으로 정규화 (Control `ValidateAndNormalizeStatus`와 동일). `ts`는 서버 수신 시각.

**(b) 작업 실패 통보** — 이미지의 표 (createVM/bootVM/forceShutDownVM/deleteVM 별 500 오류)

```json
{"uuid": "6f1c...", "operation": "createVM", "code": 500,
 "errorType": "error Generating Domain", "message": "디스크/ISO/XML 생성 실패"}
```

> ⚠️ **가정**: 이미지에는 콜백의 오류 표만 있고 바디 필드 이름이 없습니다. 위 필드 이름(`uuid`, `operation`, `code`, `errorType`, `message`)은 이 구현의 가정이며 Core 팀 확인이 필요합니다. 키는 대소문자를 구분하지 않고 받습니다(`UUID`/`uuid`, `error type`/`errorType`).

| operation | 처리 |
|---|---|
| `createVM` | 해당 VM의 최근 create 작업을 `failed`로, VM `state=failed`, **보상 작업(`vm.compensate_create`) enqueue** (CMS 회수·Guacamole·Redis·core_base·예약 반환) |
| `bootVM` | 최근 start 작업 `failed` (VM state는 `stopped` 유지) |
| `forceShutDownVM` | 최근 shutdown 작업 `failed` (`running` 유지) |
| `deleteVM` | 최근 delete 작업 `failed`, VM `state=failed` (다시 삭제 가능) |

응답 200 `{"result": "status_updated"|"job_failed"|"ignored"}`, 400 바디 오류, 404 VM 없음(상태 통보 제외).

---

### 4.3 Core 연결·삭제 (2026-12-05 추가, [07장](./07-core-lifecycle.md) 3·5장)

| 메서드 | 경로 | 인증 | 설명 |
|---|---|---|---|
| POST | `/internal/cores/connect` | `X-Join-Token` | Core 설치 마지막·부팅 시. `{machine_id, address, hostname?, vms?}` → `{core_id, core_token, result, events_url, callback_url, restored, missing, unknown}` |
| POST | `/internal/cores/decommission` | `X-Core-Token` (Core 발급 토큰) | Core 삭제 요청 → 202 |

hook·콜백의 `X-Core-Token`은 connect 로 받은 Core별 토큰을 쓰고, 기존 공용 `CORE_EVENT_TOKEN`도 이행 기간 동안 받습니다.

## 5. Core 호출 명세 (NEW Core - Back API)

`CoreClient`가 감싸는 엔드포인트. 모든 GET도 **JSON 바디**로 파라미터를 보냅니다 (Core 규약).

| 메서드 | 경로 | 요청 바디 | 성공 | 워커 해석 |
|---|---|---|---|---|
| POST | `/createVM` | 아래 예시 | 200 `{"message":"CreateVm operation success"}` | 400 → 영구 실패. 409/“이미 존재” → `allUUIDStatusList`에 있으면 성공. 타임아웃 → 존재 확인 후 판정 |
| POST | `/bootVM` | `{"uuid"}` | 200 `BootVM operation success` | 500 → `statusVM(dataType 0)`의 `currentState==1`이면 성공 |
| POST | `/forceShutDownVM` | `{"uuid"}` | 200 | 500 `failed in Deleting domain`(이미 꺼짐) → `currentState==5`면 성공 |
| POST | `/deleteVM` | `{"uuid", "deleteType": 0}` | 200 `Deleting Vm operation success` | 500 `Domain Not Found` → 성공 (이미 삭제) |
| GET | `/statusVM` | `{"uuid", "dataType"}` | 200 `{information, message}` | dataType 0: `{currentState, uuid, guestInfo[]}` / 1~5: `{state, maxMem, mem, vcpu, cpuTime}` |
| GET | `/statusHost` | `{"host_dataType"}` | 200 `{information}` | 0 CPU `{system_time, idle_time, usage_percent, vcpu_status{total,allocated,sleeping,idle}}`, 1 Memory `{total_gb,...}`, 2 Disk, 3 System, 4 General |
| GET | `/vmAllInfo` | — | 200 | 관리용 |
| GET | `/allUUIDs` | — | 200 | 관리용 |
| GET | `/allUUIDStatusList` | — | 200 `[{UUID, currentState}]` (형식은 관대하게 파싱) | 존재 확인, 상태 보정 |
| GET | `/metrics` | — | Prometheus text | 패스스루 |

**createVM 요청**

```json
{
  "domName": "<vm uuid>", "uuid": "<vm uuid>", "os": "<os 이름>",
  "hwInfo": {"cpu": 2, "memory": 4, "disk": 20},
  "network": {"ips": ["<CMS IP>"], "NetType": 0},
  "users": [{"name": "doddle", "groups": "wheel", "passWord": "<env>", "ssh": ["<생성한 공개키>"]}],
  "sdnUUID": "<CMS sdnUUID>", "macAddr": "<CMS MAC>"
}
```

**에러 분류** (`CoreError`)

| 조건 | 분류 | 워커 동작 |
|---|---|---|
| 연결 실패·응답 없음(Core 패닉 포함)·타임아웃 | `CoreUnavailableError` (일시) | 재시도 (지수 백오프) |
| HTTP 400 | `CoreBadRequestError` (영구) | 재시도 없이 실패/보상 |
| HTTP 409 | `CoreConflictError` | 작업별 해석 |
| HTTP 5xx | `CoreOperationError(error_type)` | 작업별 해석, 해석 불가면 일시 오류로 재시도 |

## 6. 외부 연동 (Control에서 가져온 부분)

| 대상 | 호출 | 비고 |
|---|---|---|
| CMS | `POST http://{CMS_HOST}/New/Instance {"Subnet":"10.0.3."}` → `{IP, macAddr, sdnUUID}` / `DELETE` 같은 경로 `{"IP"}` | 신규 서브넷은 `core_base.subnet.last_subnet`을 Redis 락 `lock:cms:subnet` 안에서 계산·선점 |
| Guacamole DB | `guacamole_entity/user/connection/connection_parameter/connection_permission` | 해시 `SHA256(password + HEX_UPPER(salt))` (Go 구현과 동일) |
| Guacamole REST | `POST {GUAC_BASE_URL}/api/tokens` form `username=<uuid>&password=<guac_pass>` | `authToken` 반환 |
| core_base | `inst_info`, `inst_loc`, `subnet`, `InstanceType`, `os` | 기존 스키마 유지 |
