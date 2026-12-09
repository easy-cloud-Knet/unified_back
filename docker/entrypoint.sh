#!/bin/sh
# 사용법: entrypoint.sh <api|internal|worker-cores|worker-core <core_id>|worker-maint|beat|join-info|...>
set -e
role="${1:-api}"
case "$role" in
  api)
    exec uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers "${API_WORKERS:-2}" --proxy-headers ;;
  internal)
    exec uvicorn app.internal_main:app --host 0.0.0.0 --port 8001 ;;
  worker-cores)
    # 공용 Core 워커: DB에 등록된 모든 Core 큐(core.<id>)를 구독하고, 새 Core가 연결되면 자동으로 추가 구독한다.
    exec celery -A app.workers.celery_app worker -Q "${CORE_BOOTSTRAP_QUEUE:-core._bootstrap}" \
      -c "${CORE_CONCURRENCY:-4}" -n "cores@%h" --prefetch-multiplier=1 -l "${LOG_LEVEL:-INFO}" ;;
  worker-core)
    # 특정 Core 전용 워커 (선택)
    core_id="${2:?core id required (예: worker-core core1)}"
    exec celery -A app.workers.celery_app worker -Q "core.${core_id}" -c "${CORE_CONCURRENCY:-2}" \
      -n "${core_id}@%h" --prefetch-multiplier=1 -l "${LOG_LEVEL:-INFO}" ;;
  worker-maint)
    exec celery -A app.workers.celery_app worker -Q maintenance -c 2 -n "maint@%h" -l "${LOG_LEVEL:-INFO}" ;;
  beat)
    exec celery -A app.workers.celery_app beat --schedule /tmp/celerybeat-schedule -l "${LOG_LEVEL:-INFO}" ;;
  join-info)
    # 백 설치 시 Core 설치에 입력할 접속 URL·가입 토큰 출력
    exec python -m app.cli join-info ;;
  *)
    exec "$@" ;;
esac
