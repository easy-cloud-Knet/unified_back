# Doddle Unified Backend

WEB-BE(doddle_was)와 KWS_Control을 합친 Python 백엔드입니다. FastAPI(사용자 API) + Celery(Core 연동 작업).

| 문서 | 내용 |
|---|---|
| [docs/01-api-spec.md](docs/01-api-spec.md) | 외부·내부 API, Core(NEW Core-Back API) 호출 명세 |
| [docs/02-architecture.md](docs/02-architecture.md) | 계층·클래스 구조 (OOP) |
| [docs/03-test-design.md](docs/03-test-design.md) | 테스트 설계 (케이스 ID별) |
| [docs/04-progress.md](docs/04-progress.md) | 진행 기록, 바뀐 동작, 확인 필요 사항, 실행 방법 |
| [docs/05-fe-migration-guide.md](docs/05-fe-migration-guide.md) | FE 수정 가이드 (SSE, 202 비동기, 관리자 페이지) |
| [docs/06-system-diagrams.md](docs/06-system-diagrams.md) | 토폴로지·상태도·시퀀스 다이어그램 |
| [docs/07-core-lifecycle.md](docs/07-core-lifecycle.md) | Core 연결·끊김·재연결·삭제 (회의 결정 반영) |
| [docs/08-deployment.md](docs/08-deployment.md) | GitHub Actions CI + self-hosted runner 배포, 롤백, 환경 변수(Secrets) 관리·확인 |

## 빠른 시작

```bash
uv sync                                  # .venv 생성, dev 그룹 포함 (uv.lock 기준)
uv run pytest                            # 150개

cp .env.example .env                     # 값 채우기
docker compose up -d --build             # 운영 구성
docker compose --profile local up -d     # MySQL 포함 로컬 구성
docker compose run --rm api join-info    # Core 설치 때 입력할 CORE_JOIN_URL / CORE_JOIN_TOKEN
```

## Core 연결 (Core 호스트에서)

```bash
# Core 설치 마지막 단계: 백의 join-info 값을 입력 → 백에 연결, /etc/kws/hook.env 생성
sudo CORE_ADDRESS=10.5.15.10:8080 scripts/kws-core-connect.sh --install
# 부팅 때마다 재연결 (꺼졌다 켜진 Core를 백이 VM 목록으로 확인 후 그대로 연결)
sudo cp scripts/kws-core-connect.sh /usr/local/bin/ && sudo cp scripts/kws-core-connect.service /etc/systemd/system/
sudo systemctl enable kws-core-connect.service
# libvirt hook
sudo cp scripts/kws-qemu-hook.sh /etc/libvirt/hooks/qemu
# Core 삭제(언인스톨) 과정에서: 백에 삭제 요청 → 관리자가 VM 삭제/마이그레이션 결정
sudo scripts/kws-core-decommission.sh "uninstall"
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
| `worker-cores` | `entrypoint.sh worker-cores` | 등록된 모든 Core 큐(`core.<id>`)를 구독, 새 Core 연결 시 자동 추가 |
| (선택) `worker-core-<id>` | `entrypoint.sh worker-core <id>` | 특정 Core 전용 워커 |
| `worker-maint` | `entrypoint.sh worker-maint` | Core별 sync_core / sync_vm_states (fanout), reap_jobs, 큐 구독 보정 |
| `beat` | `entrypoint.sh beat` | 정확히 1개 |
