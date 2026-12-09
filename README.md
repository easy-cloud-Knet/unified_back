# Doddle Unified Backend

WEB-BE(doddle_was)와 KWS_Control을 합친 Python 백엔드입니다. FastAPI(사용자 API) + Celery(Core 연동 작업).

| 문서 | 내용 |
|---|---|
| [docs/01-api-spec.md](docs/01-api-spec.md) | 외부·내부 API, Core(NEW Core-Back API) 호출 명세 |
| [docs/02-architecture.md](docs/02-architecture.md) | 계층·클래스 구조 (OOP) |
| [docs/03-test-design.md](docs/03-test-design.md) | 테스트 설계 (케이스 ID별) |
| [docs/04-progress.md](docs/04-progress.md) | 진행 기록, 바뀐 동작, 확인 필요 사항, 실행 방법 |

## 빠른 시작

```bash
uv sync                                  # .venv 생성, dev 그룹 포함 (uv.lock 기준)
uv run pytest                            # 116개

cp .env.example .env                     # 값 채우기
docker compose up -d --build             # 운영 구성
docker compose --profile local up -d     # MySQL 포함 로컬 구성
```

## 의존성 관리 (uv)

`requirements.txt`는 쓰지 않습니다. 의존성은 `pyproject.toml`에 선언하고 `uv.lock`으로 버전을 고정합니다. 두 파일을 함께 커밋합니다.

```bash
uv add "httpx==0.28.1"               # 런타임 의존성 추가 (pyproject + uv.lock 갱신)
uv add --dev "pytest==8.3.5"         # 개발·테스트 전용 (dependency-groups.dev)
uv remove <패키지>                    # 제거
uv lock --upgrade-package <패키지>    # 특정 패키지만 올리기
uv sync --frozen                     # lock 그대로 설치 (CI·Docker와 같은 방식)
```

Docker 이미지는 `uv sync --frozen --no-dev`로 런타임 의존성만 설치합니다. lock이 `pyproject.toml`과 맞지 않으면 빌드가 실패하므로, 의존성을 바꾼 뒤에는 반드시 `uv add`/`uv lock` 결과를 커밋합니다.

## 프로세스

| 서비스 | 명령 | 비고 |
|---|---|---|
| `api` | `entrypoint.sh api` | :8000, FE용 |
| `api-internal` | `entrypoint.sh internal` | :8001, Core hook/콜백, 내부망 바인드 |
| `worker-core-<id>` | `entrypoint.sh worker-core <id>` | Core마다 1개, 동시성 2 |
| `worker-maint` | `entrypoint.sh worker-maint` | sync_core / sync_vm_states / reap_jobs |
| `beat` | `entrypoint.sh beat` | 정확히 1개 |
