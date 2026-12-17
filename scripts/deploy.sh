#!/usr/bin/env bash
# self-hosted runner 에서 실행하는 배포 스크립트 (.github/workflows/deploy.yml 이 호출). 수동 실행도 가능:
#   ENV_FILE=/path/to/.env scripts/deploy.sh prod
#
# 1) 테스트 이미지 빌드 (빌드 중 pytest, 실패하면 여기서 중단 → 기존 컨테이너는 그대로)
# 2) 런타임 이미지 빌드 (태그 = 커밋 SHA)
# 3) docker compose up (프로젝트 이름 doddle-<env>, dev·prod 가 한 호스트에 같이 있어도 분리)
# 4) api·api-internal healthcheck + 전 서비스 running 확인
# 5) 실패하면 직전 태그로 롤백, 성공하면 오래된 이미지 정리
set -euo pipefail

ENV_NAME="${1:?usage: deploy.sh <dev|prod>}"
PROJECT="doddle-${ENV_NAME}"
ENV_FILE="${ENV_FILE:-.env}"
IMAGE="${IMAGE:-doddle-unified-back}"
TAG="${TAG:-$(git rev-parse --short=12 HEAD)}"
HEALTH_TIMEOUT="${HEALTH_TIMEOUT:-120}"      # 초
ROLLBACK_HEALTH_TIMEOUT="${ROLLBACK_HEALTH_TIMEOUT:-180}"
KEEP_IMAGES="${KEEP_IMAGES:-3}"              # 남겨 둘 이전 태그 수 (롤백용)
BUILD_SECRET=()
[ -n "${BUILD_CA:-}" ] && BUILD_SECRET=(--secret "id=build_ca,src=${BUILD_CA}")

[ -f "$ENV_FILE" ] || { echo "env file not found: $ENV_FILE" >&2; exit 1; }
export IMAGE
compose() { docker compose -p "$PROJECT" --env-file "$ENV_FILE" "$@"; }
log() { echo "::group::$*" 2>/dev/null || true; echo "[deploy:$ENV_NAME] $*"; }
endlog() { echo "::endgroup::" 2>/dev/null || true; }

log "test image ($IMAGE:$TAG-test)"
docker build --network host "${BUILD_SECRET[@]}" --target test -t "$IMAGE:$TAG-test" .
docker image rm "$IMAGE:$TAG-test" >/dev/null 2>&1 || true
endlog

log "runtime image ($IMAGE:$TAG)"
docker build --network host "${BUILD_SECRET[@]}" --target runtime -t "$IMAGE:$TAG" .
endlog

log "pull external images (redis)"
compose pull redis          # 외부 이미지만 받는다. 자체 이미지는 아래 up 에서 --pull never 로 방금 빌드한 것만 쓴다
endlog

PREV_TAG=$(docker inspect --format '{{.Config.Image}}' "${PROJECT}-api-1" 2>/dev/null | sed 's/.*://' || true)
echo "previous tag: ${PREV_TAG:-none}"

up() { TAG="$1" compose up -d --no-build --pull never --remove-orphans; }

healthy() {
  local deadline=$((SECONDS + ${1:-$HEALTH_TIMEOUT})) svc state
  while [ $SECONDS -lt $deadline ]; do
    local ok=1
    for svc in api api-internal; do
      state=$(docker inspect --format '{{.State.Health.Status}}' "${PROJECT}-${svc}-1" 2>/dev/null || echo missing)
      [ "$state" = healthy ] || ok=0
    done
    if [ $ok = 1 ]; then
      # 재시작 반복 중인 서비스가 없어야 한다
      local bad
      bad=$(compose ps --all --format '{{.Service}} {{.State}}' | awk '$2 != "running" {print}')
      [ -z "$bad" ] && return 0
      echo "not running: $bad"
    fi
    sleep 3
  done
  return 1
}

log "compose up ($PROJECT, tag $TAG)"
up "$TAG"
endlog

if healthy; then
  echo "deployed $IMAGE:$TAG to $PROJECT"
  TAG="$TAG" compose ps
  # 오래된 이미지 정리 (현재 + 이전 KEEP_IMAGES 개만 남김). 다른 프로젝트 이미지는 건드리지 않는다.
  docker images "$IMAGE" --format '{{.Tag}}' | grep -v -e '-test$' -e "^${TAG}$" -e '^latest$' \
    | tail -n +$((KEEP_IMAGES + 1)) | xargs -r -I{} docker image rm "$IMAGE:{}" >/dev/null 2>&1 || true
  exit 0
fi

echo "::error::health check failed for $IMAGE:$TAG" 2>/dev/null || true
compose logs --tail 80 api api-internal || true
if [ -n "$PREV_TAG" ] && [ "$PREV_TAG" != "$TAG" ]; then
  log "rollback to $PREV_TAG"
  up "$PREV_TAG"
  if healthy "$ROLLBACK_HEALTH_TIMEOUT"; then echo "rolled back to $IMAGE:$PREV_TAG"; else echo "::error::rollback also unhealthy"; fi
  endlog
fi
exit 1
