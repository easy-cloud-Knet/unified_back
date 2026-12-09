# 05. FE 수정 가이드 (통합 백엔드 대응)

> 작성일: 2026-11-23 · 대상: **KWS_FE `dev`** (`d22380f`, 2026-06-02) · 백엔드: `unified_back` v0.1
> 관련 문서: [01-api-spec.md](./01-api-spec.md) (API 계약), [04-progress.md](./04-progress.md) (바뀐 동작 요약)

## 0. 한눈에 보기

통합 백엔드에서 **VM 명령(생성·시작·정지·삭제)이 비동기**가 됐습니다. 요청하면 바로 `202 + job_id`가 오고, 실제 결과는 **SSE 이벤트 `vm.job`** 으로 옵니다. FE에서 바꿔야 할 일은 크게 네 가지입니다.

| # | 바꿀 것 | 이유 | 파일 |
|---|---|---|---|
| 1 | SSE를 **`/api/events/stream` 하나**로 통합하고, **이름 있는 이벤트**(`addEventListener`)로 받기 | 지금 코드는 `onmessage`만 써서 서버가 보내는 `invitation`·`admin_req` 이벤트를 **한 번도 받지 못함** (아래 2.1) | `NavBar.tsx` → 새 `services/events.ts` |
| 2 | 명령 응답 202 처리: "요청됨" 상태로 두고 `vm.job` 결과로 확정 | 지금은 응답 200을 성공으로 보고 화면을 바로 바꿈 | `VMManageModal.tsx`, `VMManage.tsx`, `VMCreate.tsx` |
| 3 | VM 목록·상세에 새 필드 **`state`** 표시 (`creating`/`deleting`/`failed`) | 생성 중·삭제 중·실패한 VM을 구분 | `types/vm.ts`, `MappingToKor.ts`, `VMManage.tsx` |
| 4 | 새 오류 코드 처리: **409**(용량 부족·작업 진행 중), **403**(권한 없음) | 지금은 실패해도 200이라 오류 처리 경로가 거의 없음 | 명령을 보내는 모든 곳 |

API 경로·요청 바디는 **바뀌지 않았습니다** (`POST /api/vm/`, `PATCH /api/vm/{id}/state`, `DELETE /api/vm/{id}` 등 그대로). 응답 코드와 응답 바디만 바뀝니다.

---

## 1. 토폴로지

### 1.1 배포 구성 (권장)

SSE는 쿠키(`accessToken`)로 인증합니다. FE가 쿠키를 `js-cookie`로 **FE 도메인에 `SameSite=Strict`** 로 저장하므로, API가 다른 도메인이면 브라우저가 쿠키를 보내지 않습니다. 그래서 **FE nginx가 `/api`를 백엔드로 프록시해 같은 출처로 만드는 구성**을 권장합니다 (2.6).

```mermaid
flowchart LR
    subgraph BROWSER["브라우저"]
        UI["React 화면"]
        AX["axiosClient - REST"]
        ES["EventSource - SSE 1개"]
    end

    subgraph FEHOST["FE 서버"]
        NG["nginx :80"]
        STATIC["정적 파일 index.html"]
    end

    subgraph BACK["통합 백엔드 docker compose"]
        API["api :8000 FastAPI"]
        INT["api-internal :8001"]
        WK["worker-core-core1 Celery"]
        WM["worker-maint"]
        BEAT["beat"]
        RD[("Redis 상태, pubsub, 큐")]
        DB[("MySQL")]
    end

    CORE["KWS_Core"]

    UI --> AX
    UI --> ES
    AX -->|"HTTPS /api/..."| NG
    ES -->|"GET /api/events/stream 쿠키"| NG
    NG --> STATIC
    NG -->|"proxy_pass, buffering off"| API
    API --> DB
    API -->|"작업 enqueue"| RD
    RD --> WK
    WK -->|"createVM, bootVM ..."| CORE
    CORE -->|"hook 이벤트"| INT
    INT -->|"PUBLISH vm.status"| RD
    WK -->|"PUBLISH vm.job"| RD
    RD -->|"SUBSCRIBE user:id:events"| API
    BEAT --> RD
    RD --> WM
```

### 1.2 FE 내부 구조 (변경 후)

```mermaid
flowchart TB
    subgraph SERVICES["services"]
        APIC["api.ts - axiosClient 그대로"]
        EVB["events.ts - 신규: EventSource 1개 + 구독 API"]
        JOBS["jobs.ts - 신규: waitForJob, SSE 실패 시 폴링"]
    end

    subgraph PAGES["화면"]
        NAV["NavBar - 초대 알림"]
        MANAGE["VMManage - 목록"]
        MODAL["VMManageModal - 상세, 토글, 콘솔"]
        CREATE["VMCreate - 생성"]
    end

    NAV -->|"invitation, admin_req, snapshot"| EVB
    MANAGE -->|"vm.job, vm.status, snapshot"| EVB
    MODAL -->|"vm.job, vm.status"| EVB
    MODAL --> JOBS
    CREATE --> APIC
    MANAGE --> APIC
    MODAL --> APIC
    JOBS --> EVB
    JOBS --> APIC
```

EventSource는 **앱 전체에서 1개만** 엽니다. 브라우저는 HTTP/1.1에서 도메인당 연결이 6개라, 화면마다 SSE를 열면 다른 요청이 막힙니다.

---

## 2. 파일별 수정

### 2.1 `src/components/navbar/NavBar.tsx` — 지금 코드의 문제

```ts
// 현재 코드 (dev)
const eventSource = new EventSource(
  `/api/vm/shared-users/invitations/stream?token=${accessToken}`,
);
eventSource.onmessage = (e) => {
  const data = JSON.parse(e.data);
  if (data.type === "admin_change_request") { ... }
};
eventSource.onerror = () => { eventSource.close(); };
```

| 문제 | 영향 |
|---|---|
| 서버는 `event: invitation`, `event: admin_req`, `event: snapshot`처럼 **이름 있는 이벤트**를 보냄. `onmessage`는 이름 없는(`message`) 이벤트만 받음 | 초대 알림이 실시간으로 **절대 오지 않음** |
| `data.type`을 검사하지만 서버 data에는 `type` 필드가 없음 (이벤트 이름이 곧 종류) | 조건이 항상 거짓 |
| `?token=` 쿼리는 서버가 읽지 않음 (쿠키 `accessToken`으로 인증) | API가 다른 도메인이면 401 |
| 상대 경로 `/api/...`인데 FE nginx에 `/api` 프록시가 없음 | 요청이 `index.html`로 떨어짐 |
| `onerror`에서 `close()` | 서버 재시작·네트워크 끊김 후 **재연결하지 않음** |

→ 2.2의 `events.ts`로 바꾸고 NavBar는 구독만 합니다.

```ts
// NavBar.tsx (변경 후)
useEffect(() => {
  if (!isAuthenticated) return;
  fetchInvitations();                       // 첫 화면 (snapshot과 중복돼도 무방)
  const offs = [
    events.on("snapshot", (d) => updateAlarmState({ pending_requests: d.pending_requests })),
    events.on("invitation", () => fetchInvitations()),
    events.on("admin_req", () => fetchInvitations()),
  ];
  return () => offs.forEach((off) => off());
}, [isAuthenticated]);
```

### 2.2 신규 `src/services/events.ts` — SSE 단일 연결

```ts
import { VmJobEvent, VmStatusEvent, EventSnapshot } from "@/types/vm";

type EventMap = {
  snapshot: EventSnapshot;
  "vm.job": VmJobEvent;
  "vm.status": VmStatusEvent;
  "vm.state": { vm_uuid: string; state: VmState; reason: string };   // 7장
  "core.alert": CoreAlert;                                            // 7장, 관리자만 받음
  invitation: Record<string, unknown>;
  admin_req: Record<string, unknown>;
};
type Handler<K extends keyof EventMap> = (data: EventMap[K]) => void;

class EventBus {
  private source: EventSource | null = null;
  private handlers = new Map<string, Set<(d: unknown) => void>>();
  private retryTimer: number | null = null;

  connect() {
    if (this.source) return;
    // 같은 출처(/api 프록시)면 쿠키가 자동으로 붙음. 다른 도메인이면 withCredentials 필요.
    this.source = new EventSource("/api/events/stream", { withCredentials: true });
    (Object.keys({ snapshot: 1, "vm.job": 1, "vm.status": 1, "vm.state": 1, "core.alert": 1, invitation: 1, admin_req: 1 }) as string[])
      .forEach((name) =>
        this.source!.addEventListener(name, (e) => {
          const data = JSON.parse((e as MessageEvent).data || "{}");
          this.handlers.get(name)?.forEach((h) => h(data));
        }),
      );
    this.source.onerror = () => {
      // 브라우저가 retry: 3000 으로 자동 재연결한다. CLOSED(인증 만료 등)일 때만 직접 다시 연다.
      if (this.source?.readyState === EventSource.CLOSED) {
        this.disconnect();
        this.retryTimer = window.setTimeout(() => this.connect(), 5000);
      }
    };
  }

  disconnect() {
    this.source?.close();
    this.source = null;
    if (this.retryTimer) window.clearTimeout(this.retryTimer);
  }

  on<K extends keyof EventMap>(name: K, handler: Handler<K>) {
    const set = this.handlers.get(name) ?? new Set();
    set.add(handler as (d: unknown) => void);
    this.handlers.set(name, set);
    return () => set.delete(handler as (d: unknown) => void);
  }

  get connected() {
    return this.source?.readyState === EventSource.OPEN;
  }
}

export const events = new EventBus();
```

- 로그인 성공 시 `events.connect()`, 로그아웃 시 `events.disconnect()` (`AuthContext.tsx`의 `login`/`logout`).
- 재연결하면 서버가 **`snapshot`을 다시 보내므로** 끊긴 동안 놓친 변화는 snapshot으로 맞춥니다. `Last-Event-ID` 처리는 필요 없습니다.
- `ping`은 30초마다 오는 연결 유지용이라 구독하지 않아도 됩니다.

### 2.3 신규 `src/services/jobs.ts` — 작업 완료 대기

```ts
import axiosClient from "@/services/api";
import { events } from "@/services/events";
import { VmJobEvent } from "@/types/vm";

/** job이 succeeded/failed 가 될 때까지 기다린다. SSE가 없으면 2초 폴링. */
export function waitForJob(jobId: string, timeoutMs = 10 * 60_000): Promise<VmJobEvent> {
  return new Promise((resolve, reject) => {
    const done = (job: VmJobEvent) => {
      cleanup();
      job.state === "succeeded" ? resolve(job) : reject(job);
    };
    const off = events.on("vm.job", (job) => {
      if (job.job_id === jobId && (job.state === "succeeded" || job.state === "failed")) done(job);
    });
    const poll = window.setInterval(async () => {
      if (events.connected) return;
      const { data } = await axiosClient.get(`/jobs/${jobId}`);
      if (data.state === "succeeded" || data.state === "failed") done({ ...data, at: data.updated_at });
    }, 2000);
    const timer = window.setTimeout(() => { cleanup(); reject(new Error("timeout")); }, timeoutMs);
    const cleanup = () => { off(); window.clearInterval(poll); window.clearTimeout(timer); };
  });
}
```

### 2.4 `src/types/vm.ts`, `src/utils/MappingToKor.ts`

```ts
// types/vm.ts 에 추가
export type VmState = "creating" | "running" | "stopped" | "deleting" | "deleted" | "failed"
  | "disconnected";   // Core 연결 끊김 (7장)
export type JobOp = "create" | "start" | "shutdown" | "delete";
export type JobState = "queued" | "running" | "succeeded" | "failed" | "compensating";

export type CurrentStatus =
  | "prepare begin" | "start begin" | "started begin" | "stopped end" | "release end"
  | "restore begin" | "unknown";            // restore 추가, 기존 오타 restort 제거

export interface VmJobEvent {
  job_id: string; vm_uuid: string; op: JobOp; state: JobState;
  step: string | null; error: string | null; at: string;
}
export interface VmStatusEvent { vm_uuid: string; status: CurrentStatus; ts: number; }
export interface EventSnapshot {
  vms: VMInitStatus[]; jobs: (VmJobEvent & { attempts: number })[];
  pending_requests: PendingRequestItem[];
}

// VM 인터페이스에 추가
export interface VM {
  // ...기존 필드
  state: VmState;
  currentJobId: string | null;
  error: string | null;
}
```

**화면 표시 규칙**: `state`가 `creating`/`deleting`/`failed`이면 그것을 우선 표시하고, 아니면 기존처럼 `status`(libvirt 상태)를 표시합니다.

```ts
// MappingToKor.ts 에 추가
export const displayStatus = (state: VmState, status: CurrentStatus) => {
  if (state === "creating") return "생성중";
  if (state === "deleting") return "삭제중";
  if (state === "failed") return "오류";
  if (state === "disconnected") return "연결 끊김";
  return currentStatusMapping(status);
};
```

### 2.5 화면별 변경

| 파일 | 지금 | 바꿀 점 |
|---|---|---|
| `pages/VMCreate.tsx` | `POST /vm/` 를 `count`번 순차 호출, 하나라도 예외면 "생성 실패" 알림 후 종료 | 응답 **202** 의 `vm_id`, `job_id`를 모아 바로 `/manage`로 이동. **409 `no capacity`** 이면 "현재 자원이 부족합니다" 안내 후 남은 생성 중단. 400은 입력 오류 안내. `ip: "0.0.0.0"`, `amount`는 보내도 무시되므로 그대로 둬도 됨 |
| `pages/VMManage.tsx` 목록 | `GET /vm/status` 1회 | 응답에 `state`, `current_job_id`, `error` 추가됨 → `VM` 타입에 매핑. `events.on("snapshot")`으로 목록 교체, `vm.job`/`vm.status`로 해당 행만 갱신 |
| `pages/VMManage.tsx` 삭제 | `DELETE` 성공(200)이면 **목록에서 바로 제거** | **202 면 행을 `deleting`으로 표시**하고, `vm.job`이 `succeeded`가 되면 제거. `failed`면 `error` 표시 + "다시 삭제" 가능. 403(공유 사용자)·409(진행 중) 안내 |
| `vmManage/VMManageModal.tsx` 토글 | `PATCH /state` 응답이 오면 바로 `started begin`/`stopped`로 바꿈 | 202 받으면 토글을 **비활성 + 진행 표시**, `waitForJob(job_id)` 결과로 확정. 실패하면 토글 원복 + `error` 표시. **409 `job in progress`** 이면 원복 + "다른 작업이 진행 중" |
| `vmManage/VMManageModal.tsx` 상세 | `GET /vm/{id}/status` | `state`·`current_job_id`·`error` 추가됨. `current_job_id`가 있으면 토글·삭제·콘솔 버튼 비활성. **403**이면 모달 닫기 |
| `vmManage/VMManageModal.tsx` 콘솔 | `GET /vm/{id}/connect` | VM이 `creating`/`deleting`/`failed`면 **409** → 버튼을 미리 비활성. 502는 "콘솔 서버 오류" |
| `vmManage/VMManageModal.tsx` | `statusToToggle`에 `"run"` 비교 | `status` 값으로 `"run"`은 오지 않음. `started begin`, `start begin`만 켜짐으로 판단 |
| `contexts/AuthContext.tsx` | — | `login` 후 `events.connect()`, `logout` 시 `events.disconnect()` |

### 2.6 배포: `nginx.conf` (권장) 또는 쿠키 설정

**권장: FE nginx가 `/api`를 백엔드로 프록시** (같은 출처 → 쿠키 자동 전송, CORS 불필요)

```nginx
location /api/ {
    proxy_pass http://<backend-host>:8000;
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto $scheme;
}

location = /api/events/stream {
    proxy_pass http://<backend-host>:8000;
    proxy_http_version 1.1;
    proxy_set_header Connection "";
    proxy_buffering off;          # SSE 필수 (서버도 X-Accel-Buffering: no 를 보냄)
    proxy_cache off;
    proxy_read_timeout 1h;        # 30초 ping 보다 길게
}
```

이 경우 `services/api.ts`의 `baseURL`을 `"/api"`로 바꿔도 됩니다.

**대안: API를 다른 도메인으로 유지**할 경우
- 쿠키를 상위 도메인으로 저장: `Cookies.set("accessToken", t, { domain: ".doddle.kr", sameSite: "Lax", secure: true })`
- `new EventSource(\`https://${API_DOMAIN}/api/events/stream\`, { withCredentials: true })`
- 백엔드 `.env`의 `CORS_ORIGINS`에 FE 출처를 추가 (백엔드 담당)

---

## 3. 시퀀스 다이어그램

### 3.1 로그인 후 SSE 연결과 재연결

```mermaid
sequenceDiagram
    participant UI as FE 화면
    participant EB as events.ts
    participant NG as nginx
    participant API as api
    participant RD as Redis pubsub

    UI->>API: POST /api/users/login
    API-->>UI: 200 access_token, refresh_token
    UI->>UI: Cookies.set accessToken
    UI->>EB: events.connect()
    EB->>NG: GET /api/events/stream (쿠키)
    NG->>API: proxy, buffering off
    API->>RD: SUBSCRIBE user:id:events
    API-->>EB: retry 3000, event snapshot {vms, jobs, pending_requests}
    EB-->>UI: snapshot 핸들러 - 목록, 알림 갱신
    loop 연결 유지
        alt 이벤트 발생
            RD-->>API: vm.job / vm.status / invitation / admin_req
            API-->>EB: 같은 이름의 event
            EB-->>UI: 등록된 핸들러 호출
        else 30초 동안 없음
            API-->>EB: event ping
        end
    end
    Note over EB,API: 연결이 끊기면 브라우저가 3초 뒤 자동 재연결하고 snapshot을 다시 받음
```

### 3.2 VM 생성

```mermaid
sequenceDiagram
    participant UI as VMCreate
    participant API as api
    participant W as worker-core1
    participant CO as Core
    participant EB as events.ts
    participant LIST as VMManage

    UI->>API: POST /api/vm/ {name, os_id, type_id}
    alt 자원 있음
        API-->>UI: 202 {vm_id, job_id, state creating}
        UI->>LIST: navigate /manage
        LIST->>API: GET /api/vm/status
        API-->>LIST: [{vm_id, state creating, current_job_id}]
        LIST->>LIST: 생성중 표시
        W->>CO: CMS, Guacamole 준비 후 POST /createVM
        CO-->>W: 200
        W-->>EB: vm.job {job_id, state succeeded}
        EB-->>LIST: 행 state running 으로 갱신
        CO-->>EB: (hook 경유) vm.status {status started begin}
        EB-->>LIST: 실행중 표시
    else 자원 부족
        API-->>UI: 409 {detail no capacity}
        UI->>UI: 자원 부족 안내, 남은 생성 중단
    else 입력 오류
        API-->>UI: 400 {detail Invalid OS ...}
    end
```

### 3.3 시작·정지 토글

```mermaid
sequenceDiagram
    participant M as VMManageModal
    participant API as api
    participant JB as jobs.ts
    participant EB as events.ts
    participant W as worker-core1

    M->>M: 토글 비활성, 진행 표시
    M->>API: PATCH /api/vm/{id}/state {state run}
    alt 접수
        API-->>M: 202 {job_id}
        M->>JB: waitForJob(job_id)
        W-->>EB: vm.job running
        W-->>EB: vm.job succeeded
        EB-->>JB: job_id 일치
        JB-->>M: resolve
        M->>M: 토글 켜짐 확정, 활성화
    else 다른 작업 진행 중
        API-->>M: 409 {detail job in progress}
        M->>M: 토글 원복, 안내
    else 권한 없음
        API-->>M: 403
        M->>M: 토글 원복, 안내
    end
    opt 작업 실패
        EB-->>JB: vm.job failed {error}
        JB-->>M: reject
        M->>M: 토글 원복, error 표시
    end
```

### 3.4 삭제

```mermaid
sequenceDiagram
    participant L as VMManage
    participant API as api
    participant EB as events.ts
    participant W as worker-core1

    L->>API: DELETE /api/vm/{id}
    alt owner
        API-->>L: 202 {job_id, state deleting}
        L->>L: 행을 삭제중으로 표시 (아직 제거하지 않음)
        W-->>EB: vm.job {op delete, state succeeded}
        EB-->>L: 행 제거, 성공 알림
    else 공유 사용자
        API-->>L: 403
    else 생성 중 또는 작업 진행 중
        API-->>L: 409
    end
    opt Core 삭제 실패
        W-->>EB: vm.job {op delete, state failed, error}
        EB-->>L: 행 state failed, 다시 삭제 버튼
    end
```

### 3.5 공유 초대 알림

```mermaid
sequenceDiagram
    participant OW as 소유자 FE
    participant API as api
    participant RD as Redis pubsub
    participant EB as 초대받은 사람 events.ts
    participant NAV as 초대받은 사람 NavBar

    OW->>API: POST /api/vm/{id}/shared-users?email=...
    API->>RD: PUBLISH user:invitee:events invitation
    API-->>OW: 200 {msg Invitation sent (pending)}
    RD-->>EB: event invitation {vm_id, vm_name, owner_name, ...}
    EB-->>NAV: invitation 핸들러
    NAV->>API: GET /api/vm/shared-users/invitations
    API-->>NAV: {pending_requests}
    NAV->>NAV: 벨 알림 표시
    NAV->>API: PATCH /api/vm/{id}/shared-users/accept
    API-->>NAV: 200
```

---

## 4. 응답·오류 코드 정리 (FE 처리 기준)

| 요청 | 성공 | FE가 새로 처리할 오류 |
|---|---|---|
| `POST /api/vm/` | **202** `{msg, vm_id, job_id, state}` | 400 입력, **409 `no capacity`** |
| `PATCH /api/vm/{id}/state` | **202** `{msg, job_id, status:"accepted"}` | 400 잘못된 state, 403, 404, **409 `job in progress`** |
| `DELETE /api/vm/{id}` | **202** `{msg, job_id, state:"deleting"}` | 403 (owner만), 404, 409 |
| `GET /api/vm/{id}/status` | 200 (+`state`, `current_job_id`, `error`) | **403** (공유 사용자 아님) |
| `GET /api/vm/{id}/connect` | 200 `{url}` | 403, **409** (VM 준비 안 됨), 502 |
| `GET /api/jobs/{job_id}` (신규) | 200 `{job_id, op, state, step, error, ...}` | 403, 404 |

오류 바디는 `{"detail": "<문자열>"}` 입니다. `types/axios.ts`의 `ServerError`는 `detail`을 배열로 가정하는데, 422(검증 오류)만 배열이고 나머지는 문자열입니다.

```ts
export interface ServerError { detail?: string | { msg: string }[]; }
export const errorMessage = (e: AxiosError<ServerError>) => {
  const d = e.response?.data?.detail;
  return typeof d === "string" ? d : d?.[0]?.msg ?? "알 수 없는 오류";
};
```

## 5. 작업 체크리스트

- [ ] `services/events.ts`, `services/jobs.ts` 추가, `AuthContext`에서 connect/disconnect
- [ ] `NavBar.tsx`: `onmessage` + `?token=` 제거, `invitation`/`admin_req`/`snapshot` 구독
- [ ] `types/vm.ts`: `VmState`, `VmJobEvent`, `VmStatusEvent`, `EventSnapshot`, `VM.state` 추가
- [ ] `MappingToKor.ts`: `displayStatus(state, status)` 추가, 목록·모달에서 사용
- [ ] `VMCreate.tsx`: 202 처리, 409 `no capacity` 안내
- [ ] `VMManage.tsx`: 삭제 202 → `deleting` 표시 후 `vm.job`으로 제거, snapshot/vm.job/vm.status 반영
- [ ] `VMManageModal.tsx`: 토글을 `waitForJob`으로 확정, 409/403 처리, `current_job_id` 있으면 버튼 비활성
- [ ] `types/axios.ts`: `detail` 문자열 처리
- [ ] `nginx.conf`: `/api` 프록시 + SSE 설정 (또는 쿠키 도메인·CORS 대안)
- [ ] 검증: 생성 → 생성중 → 실행중, 정지/시작 토글, 삭제 → 삭제중 → 사라짐, 다른 계정에서 초대 알림 실시간 수신, 서버 재시작 후 SSE 자동 재연결

## 6. 로컬에서 맞춰 보기

백엔드 저장소의 E2E 구성으로 가짜 Core와 함께 실제 흐름을 띄울 수 있습니다 (`docs/04-progress.md` 6장).

```bash
docker compose -p doddle-e2e --env-file e2e/e2e.env \
  -f docker-compose.yml -f docker-compose.e2e.yml --profile local up -d --build
# api: http://localhost:8000 (Swagger: /docs)
```

Vite 개발 서버에서는 `vite.config.ts`에 `/api` 프록시를 두면 nginx 구성과 같은 출처 조건이 됩니다.

```ts
server: { proxy: { "/api": { target: "http://localhost:8000", changeOrigin: true } } }
```

---

## 7. Core 연결 끊김 표시와 관리자 페이지 (2026-12-05 추가)

2026-12 회의 결정으로 백엔드에 Core 수명주기가 들어갔습니다 ([07-core-lifecycle.md](./07-core-lifecycle.md)). FE에서 바꿀 점은 두 가지입니다.

### 7.1 사용자 화면: `disconnected` 상태

Core가 꺼지면 그 Core의 VM은 **`state: "disconnected"`** 가 됩니다. "꺼짐(`stopped`)"과 다른 상태이며 사용자가 켤 수 없습니다.

| 할 일 | 파일 |
|---|---|
| `VmState`에 `disconnected` 추가, 표시 문구 "연결 끊김" (회색 + 경고 아이콘 권장) | `types/vm.ts`, `MappingToKor.ts` |
| `disconnected`면 시작·정지 토글, 삭제, 콘솔 버튼 비활성. 툴팁 "서버(Core) 연결이 끊겨 조작할 수 없습니다" | `VMManageModal.tsx`, `VMManage.tsx` |
| SSE **`vm.state`** `{vm_uuid, state, reason}` 를 받으면 해당 행의 `state`를 바꾼다 (끊김, 재연결 복구, Core 삭제로 인한 `deleting`) | `services/events.ts` 구독처 |
| 409 `core disconnected`, 409 `core is being removed` 안내 문구 | 명령 보내는 곳 |

```mermaid
sequenceDiagram
    participant UI as VM 목록
    participant EB as events.ts
    participant API as api
    participant BE as 백엔드 (beat, api-internal)

    BE-->>EB: vm.state {vm_uuid, state disconnected, reason core disconnected}
    EB-->>UI: 행 state disconnected, 버튼 비활성
    UI->>API: PATCH /api/vm/{id}/state (사용자가 강제로 시도)
    API-->>UI: 409 {detail core disconnected}
    Note over BE: Core 재부팅 후 connect 재호출, VM 대조 일치
    BE-->>EB: vm.state {state running, reason core reconnected}
    EB-->>UI: 행 복구, 버튼 활성
```

### 7.2 관리자 페이지 (신규, 회의 3번의 "관리자용 GUI")

`GET /api/users/me`의 `is_admin`이 `true`일 때만 내비게이션에 "관리자" 메뉴를 보여 줍니다. 라우트 예: `/admin/cores`.

| 화면 요소 | API | 비고 |
|---|---|---|
| Core 표: id, hostname, 주소, 상태 배지(`active`/`disconnected`/`decommissioning`), 마지막 응답 시각, vCPU·메모리·디스크 (예약/전체), VM 수(상태별) | `GET /api/admin/cores` | 10~30초 주기 갱신 또는 `core.alert` 받으면 다시 조회 |
| "Core 추가" 버튼 → 접속 URL·가입 토큰 복사 모달 | `GET /api/admin/cores/join-info` | Core 설치 때 입력하는 값 |
| 행의 "삭제" 버튼 | `POST /api/admin/cores/{id}/decommission` `{reason}` | 202 후 상태 `decommissioning` |
| 삭제 요청된 Core: "VM 처리 선택" 모달 — **VM 모두 삭제** / **마이그레이션** | `POST .../decommission/decision` `{action: "delete_vms" \| "migrate"}` | `migrate`는 지금 **501** (snapshot 미구현) → "아직 지원하지 않음" 안내. `delete_vms` 응답의 `skipped`(작업 중인 VM)가 있으면 "잠시 후 다시 실행" 안내 |
| "삭제 취소" | `DELETE .../decommission` | 응답 `status`가 `active` 또는 `disconnected` |
| 알림 토스트 / 벨 | SSE `core.alert` `{kind, core_id, message, vm_count?}` | `kind`: `connected`, `reconnected`, `disconnected`, `mismatch`, `replaced`, `decommission_requested`, `removed`. `decommission_requested`는 Core가 스스로 보낸 삭제 요청이므로 "VM 처리 선택" 모달로 바로 이동하는 버튼을 붙인다 |

```mermaid
sequenceDiagram
    participant AD as 관리자 페이지
    participant EB as events.ts
    participant API as api
    participant CO as Core 삭제 스크립트

    CO->>API: (api-internal) POST /internal/cores/decommission
    API-->>EB: core.alert {kind decommission_requested, core_id, vm_count}
    EB-->>AD: 토스트 + VM 처리 선택 모달
    AD->>API: POST /api/admin/cores/{id}/decommission/decision {action migrate}
    API-->>AD: 501 VM migration is not supported yet
    AD->>API: POST /api/admin/cores/{id}/decommission/decision {action delete_vms}
    API-->>AD: 202 {deleting [...], skipped [...]}
    API-->>EB: vm.state deleting (VM 구성원들에게), vm.job succeeded ...
    API-->>EB: core.alert {kind removed}
    EB-->>AD: Core 표에서 제거
```

작업 체크리스트 추가:

- [ ] `VmState`에 `disconnected`, 표시·버튼 비활성, `vm.state` 구독
- [ ] `GET /api/users/me`로 관리자 메뉴 표시
- [ ] 관리자 Core 페이지 (목록, Core 추가 모달, 삭제 요청, VM 처리 선택, 취소, `core.alert` 토스트)

