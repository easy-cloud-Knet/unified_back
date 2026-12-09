#!/bin/sh
# 사용법: entrypoint.sh <api|internal|worker-core <core_id>|worker-maint|beat|flower|...>
set -e
role="${1:-api}"
case "$role" in
  api)
    exec uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers "${API_WORKERS:-2}" --proxy-headers ;;
  internal)
    exec uvicorn app.internal_main:app --host 0.0.0.0 --port 8001 ;;
  worker-core)
    core_id="${2:?core id required (예: worker-core core1)}"
    exec celery -A app.workers.celery_app worker -Q "core.${core_id}" -c "${CORE_CONCURRENCY:-2}" \
      -n "${core_id}@%h" --prefetch-multiplier=1 -l "${LOG_LEVEL:-INFO}" ;;
  worker-maint)
    exec celery -A app.workers.celery_app worker -Q maintenance -c 1 -n "maint@%h" -l "${LOG_LEVEL:-INFO}" ;;
  beat)
    exec celery -A app.workers.celery_app beat --schedule /tmp/celerybeat-schedule -l "${LOG_LEVEL:-INFO}" ;;
  *)
    exec "$@" ;;
esac
