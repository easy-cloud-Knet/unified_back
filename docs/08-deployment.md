# 08. 배포: GitHub Actions + self-hosted runner

> 작성일: 2026-12-06 (2026-12-08 환경 변수를 GitHub Secrets/Variables 개별 관리 + 확인 수단 추가) · 파일: `.github/workflows/ci.yml`, `deploy.yml`, `env-check.yml`, `scripts/deploy.sh`, `scripts/envctl.py`, `deploy/env.toml`

## 0. 요약

| 워크플로 | 트리거 | 러너 | 하는 일 |
|---|---|---|---|
| **CI** (`ci.yml`) | PR, `main`·`dev` push, 수동 | GitHub 호스트 (`ubuntu-latest`) | `uv sync --frozen` → `uv run pytest`, Docker 테스트·런타임 이미지 빌드, compose 설정 검사 |
| **Env check** (`env-check.yml`) | 수동 (dev / production / all) | GitHub 호스트 | 환경별로 어떤 환경 변수가 설정됐는지 표로 표시 (값은 숨김). 필수 값이 없으면 실패 |
| **Deploy** (`deploy.yml`) | `dev` push → **dev**, `main` push → **production**, 수동(환경 선택) | **self-hosted** (`[self-hosted, linux]`) | `.env` 작성 → `scripts/deploy.sh` (테스트 이미지 → 런타임 이미지 → compose up → 헬스체크 → 실패 시 롤백) |

기존 WEB-BE·Control 워크플로와 같은 브랜치 규칙(`main`=운영, `dev`=개발)과 self-hosted 방식을 따랐고, 아래를 보강했습니다.

| 기존 워크플로 | 이번 구성 |
|---|---|
| 테스트 없이 바로 배포 | 이미지 빌드 중 pytest 140개. 실패하면 **기존 컨테이너를 건드리지 않고** 중단 |
| `docker stop` 후 `run` (실패하면 서비스 없음) | 헬스체크 실패 시 **직전 이미지 태그로 자동 롤백** |
| `docker system prune -af` (같은 호스트의 **다른 서비스 이미지까지 삭제**) | 이 프로젝트 이미지만 최근 3개 남기고 정리 |
| secret 20여 개를 `-e`로 나열, 어떤 값이 필요한지 워크플로를 읽어야 앎 | 목록은 **`deploy/env.toml` 한 곳**. 값은 Environment secrets/variables 에 하나씩. 배포 시 목록에 있는 값만 `.env`로 만들고 필수 값이 없으면 이름을 알려 주며 중단 |
| `latest` 태그 | 커밋 SHA 태그 (어떤 커밋이 떠 있는지 바로 확인, 롤백 가능) |
| PR 검증 없음 | CI는 GitHub 호스트 러너에서 (외부 PR 코드가 self-hosted 서버에서 실행되지 않게) |

## 1. 토폴로지

```mermaid
flowchart LR
    subgraph GH["GitHub"]
        REPO["unified_back 저장소"]
        CI["CI - ubuntu-latest"]
        ENVS["Environments - dev, production / secrets, variables"]
        LIST["deploy/env.toml - 환경 변수 목록"]
    end

    subgraph HOST["배포 서버 (self-hosted runner 설치)"]
        RUN["actions-runner - labels self-hosted, linux"]
        DK["Docker Engine + compose v2"]
        subgraph DEV["compose project doddle-dev"]
            DAPI["api :API_PORT"]
            DINT["api-internal :INTERNAL_PORT"]
            DW["worker-cores, worker-maint, beat, redis"]
        end
        subgraph PROD["compose project doddle-prod"]
            PAPI["api :API_PORT"]
            PINT["api-internal :INTERNAL_PORT"]
            PW["worker-cores, worker-maint, beat, redis"]
        end
    end

    DB[("MySQL - 환경별 DB")]
    CORE["Core 호스트들"]
    FE["FE nginx"]

    REPO -->|"PR, push"| CI
    REPO -->|"push main/dev"| RUN
    ENVS -->|"toJSON secrets, vars"| RUN
    LIST -->|"envctl render"| RUN
    RUN --> DK
    DK --> DEV
    DK --> PROD
    FE -->|"/api"| PAPI
    PAPI --> DB
    DAPI --> DB
    CORE -->|"connect, hook"| PINT
```

dev와 prod는 compose 프로젝트 이름(`doddle-dev`, `doddle-prod`)으로 컨테이너·Redis 볼륨·네트워크가 분리됩니다. **포트는 `.env`에서 서로 다르게** 줘야 합니다 (아래 3장).

## 2. 배포 흐름

```mermaid
sequenceDiagram
    autonumber
    participant DEVL as 개발자
    participant GH as GitHub
    participant T as target 잡 (ubuntu-latest)
    participant R as self-hosted runner
    participant DK as Docker
    participant C as compose doddle-env

    DEVL->>GH: push main (또는 dev)
    GH->>T: 환경 결정 (main → production, dev → dev)
    T-->>GH: environment, env_name
    GH->>R: deploy 잡 (environment 보호 규칙 통과 후)
    R->>R: checkout, envctl report (Job Summary 에 설정 상태 표)
    R->>R: envctl render - env.toml 목록대로 secrets, vars → .env (권한 600)
    alt 필수 값 없음 또는 secret 이 Variables 에 있음
        R-->>GH: 실패 (빠진 이름만 출력, 배포 안 함)
    end
    R->>DK: docker build --target test (빌드 중 pytest)
    alt 테스트 실패
        DK-->>R: 빌드 실패
        R-->>GH: 실패 (운영 중인 컨테이너는 그대로)
    else 통과
        R->>DK: docker build --target runtime -t doddle-unified-back:SHA
        R->>C: 현재 api 컨테이너 이미지 태그 기록 (PREV)
        R->>C: compose up -d --no-build (IMAGE TAG=SHA)
        Note over C: 워커는 진행 중 작업을 끝내고 교체 (stop_grace_period 700s)
        loop HEALTH_TIMEOUT (기본 120초)
            R->>C: api, api-internal healthy? 전 서비스 running?
        end
        alt 정상
            R->>DK: 이 프로젝트의 오래된 이미지 정리 (최근 3개 유지)
            R-->>GH: 성공
        else 비정상
            R->>C: compose logs 출력
            R->>C: compose up (TAG=PREV) 롤백
            R-->>GH: 실패 (롤백 결과 표시)
        end
    end
    R->>R: .env 삭제
```

## 3. 처음 한 번 설정

### 3.1 배포 서버 (self-hosted runner)

1. Docker Engine과 compose v2 설치. 러너를 실행할 계정을 `docker` 그룹에 추가합니다 (`sudo usermod -aG docker <runner 계정>`).
2. 저장소 **Settings → Actions → Runners → New self-hosted runner** 안내대로 설치하고 서비스로 등록합니다 (`./svc.sh install && ./svc.sh start`). 레이블은 기본값 `self-hosted, linux`면 됩니다. 기존 WEB-BE·Control 러너와 같은 서버라면 저장소별로 러너를 하나씩 더 등록하거나, 조직 러너로 등록해 여러 저장소가 함께 씁니다.
3. 사내 프록시 CA가 필요한 서버라면 CA 파일 경로를 저장소 **Variables**에 `BUILD_CA_PATH`로 넣습니다 (없으면 비워 둠).
4. 운영 DB에 `sql/001_unified_backend.sql`, `sql/002_core_lifecycle.sql`을 **한 번** 적용합니다. 스키마 변경은 되돌리기 어려워 워크플로가 자동으로 적용하지 않습니다.

### 3.2 GitHub Environments와 환경 변수

**Settings → Environments**에서 `dev`, `production`을 만듭니다. `production`에는 **Required reviewers**와 **Deployment branches: `main`만** 을 걸어 두는 것을 권장합니다.

**어떤 값이 필요한지: `deploy/env.toml`** 이 유일한 목록입니다. 항목마다 이름, 종류, 필수 여부, 기본값, 설명이 있습니다.

```bash
uv run scripts/envctl.py list        # 목록 표 (이름·종류·필수·기본값·설명)
```

| `kind` | 넣는 곳 | 이유 |
|---|---|---|
| `secret` | Environment **secrets** | 비밀번호·토큰·DB URL. 넣은 뒤 값을 다시 볼 수 없음 |
| `var` | Environment **variables** | 포트·주소·주기 등. 값이 화면에 보여 확인이 쉬움 |

`secret`을 실수로 Variables에 넣으면 공개된 값이므로 배포가 그 값을 쓰지 않고 실패합니다 (Secrets로 옮기라는 경고).

**무엇이 설정돼 있는지 확인하는 방법 (세 가지)**

| 방법 | 사용 | 보여 주는 것 |
|---|---|---|
| **Actions → Env check → Run workflow** (권장) | 환경 선택 (all/dev/production) | 실행 Summary에 표: 항목마다 ✅ 설정됨 / ❌ 없음 / ⚠️ 저장 위치 틀림 / ➖ 기본값 사용. var는 값도 표시, secret은 "설정됨"만. 목록에 없는 쓸모없는 값도 따로 표시. 필수 값이 없으면 실패 |
| **매 배포** | 자동 | Deploy 실행 Summary에 같은 표 |
| **로컬** `scripts/env-status.sh production` | `gh` 로그인 + 저장소 admin | GitHub API로 secret·variable **이름**을 읽어 같은 표를 터미널에 출력 (secret 값은 API로도 읽을 수 없음) |

같은 서버에 두 환경을 띄우므로 아래 값은 환경마다 달라야 합니다.

| 변수 | dev 예시 | production 예시 | 이유 |
|---|---|---|---|
| `API_PORT` | `25122` | `25121` | 기존 WEB-BE dev/deploy 포트와 같게 두면 FE·nginx 설정을 그대로 씀 |
| `INTERNAL_PORT` | `8002` | `8001` | api-internal 호스트 포트 |
| `INTERNAL_PUBLIC_URL` | `http://<서버 내부IP>:8002` | `http://<서버 내부IP>:8001` | Core가 접속할 주소 (`join-info` 출력값) |
| `DATABASE_*` | 테스트 DB | 운영 DB | |
| `CORE_JOIN_TOKEN` | 별도 값 | 별도 값 | dev 가입 토큰으로 운영에 Core가 붙지 않게 |
| `REDIS_PASSWORD` | 별도 값 | 별도 값 | 각 프로젝트의 Redis 컨테이너 |

**새 설정을 추가할 때**: `app/config.py`에 필드를 추가하면 `deploy/env.toml`에도 항목을 넣고 `uv run scripts/envctl.py example > .env.example`로 예시 파일을 다시 만듭니다. 빠뜨리면 테스트(`tests/unit/test_env_manifest.py`)가 실패합니다.

Core 한 대는 백엔드 하나에만 연결됩니다 (`/etc/kws/hook.env`가 하나). dev 환경에는 테스트용 Core를 따로 연결하거나, Core 없이 API만 확인합니다.

### 3.3 배포 후 Core 접속 정보

```bash
docker compose -p doddle-prod run --rm api join-info
```

## 4. 수동 실행과 롤백

| 상황 | 방법 |
|---|---|
| 특정 환경 다시 배포 | Actions → Deploy → **Run workflow** → 환경 선택 |
| 이전 커밋으로 되돌리기 | 해당 커밋을 `main`에 revert push (권장), 또는 서버에서 `docker compose -p doddle-prod --env-file <.env> up -d` 를 `IMAGE`, `TAG=<이전 SHA>` 환경 변수와 함께 실행 (최근 3개 태그는 서버에 남아 있음) |
| 서버에서 직접 배포 | `ENV_FILE=/path/.env scripts/deploy.sh prod` |

`scripts/deploy.sh` 환경 변수: `ENV_FILE`(기본 `.env`), `TAG`(기본 커밋 SHA 12자리), `IMAGE`, `HEALTH_TIMEOUT`(120), `ROLLBACK_HEALTH_TIMEOUT`(180), `KEEP_IMAGES`(3), `BUILD_CA`.

## 5. 검증 (2026-12-06, 클라우드 Docker에서 `scripts/deploy.sh` 실행)

| 시나리오 | 결과 |
|---|---|
| 최초 배포 (`v1`) | 테스트 이미지 140개 통과 → 기동 → 헬스체크 통과. 이 과정에서 **api-internal `/healthz`가 Core 토큰을 요구하던 버그**를 발견해 수정 (테스트 추가) |
| 재배포 (`v2`) | 직전 태그 `v1` 기록 → 교체 → 정상. 배포된 스택에서 E2E 27단계 통과 |
| 헬스체크 실패 (`v4`, 제한 시간 1초로 강제) | 실패 감지 → `v2`로 자동 롤백 → api·api-internal healthy |
| 테스트 실패 (실패 테스트를 넣은 `v5`) | 이미지 빌드 단계에서 중단, 실행 중인 `v2` 그대로 |
| 워크플로 문법 | `actionlint` 통과 |

GitHub에서 실제 러너로 돌린 결과는 저장소 접근 권한이 생긴 뒤 확인이 필요합니다.
