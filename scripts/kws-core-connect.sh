#!/bin/sh
# Core 호스트용: 백(api-internal)에 Core를 연결한다 (07-core-lifecycle.md 3장).
#   - Core 설치 마지막 단계에서 1회 실행 (회의 결정 1)
#   - 부팅 때마다 실행 (회의 결정 2: 꺼졌다 켜진 Core가 같은 API로 재연결) → kws-core-connect.service
#
# 설치 시 입력값 (백에서 `docker compose run --rm api join-info` 로 확인):
#   CORE_JOIN_URL    예: http://10.5.15.3:8001/internal/cores/connect
#   CORE_JOIN_TOKEN  가입 토큰
#   CORE_ADDRESS     백이 이 Core API에 접근할 주소 (예: 10.5.15.10:8080)
# 입력값은 /etc/kws/join.env 에 저장되고, 응답으로 받은 Core 토큰은 /etc/kws/hook.env 에 저장된다.
set -eu
CONF_DIR=/etc/kws
JOIN_ENV=$CONF_DIR/join.env
HOOK_ENV=$CONF_DIR/hook.env
mkdir -p "$CONF_DIR"
[ -f "$JOIN_ENV" ] && . "$JOIN_ENV"

if [ "${1:-}" = "--install" ]; then
  [ -n "${CORE_JOIN_URL:-}" ] || { printf 'CORE_JOIN_URL: '; read -r CORE_JOIN_URL; }
  [ -n "${CORE_JOIN_TOKEN:-}" ] || { printf 'CORE_JOIN_TOKEN: '; read -r CORE_JOIN_TOKEN; }
  [ -n "${CORE_ADDRESS:-}" ] || { printf 'CORE_ADDRESS (host:port): '; read -r CORE_ADDRESS; }
  umask 077
  printf 'CORE_JOIN_URL=%s\nCORE_JOIN_TOKEN=%s\nCORE_ADDRESS=%s\n' \
    "$CORE_JOIN_URL" "$CORE_JOIN_TOKEN" "$CORE_ADDRESS" > "$JOIN_ENV"
fi

: "${CORE_JOIN_URL:?run with --install first}" "${CORE_JOIN_TOKEN:?}" "${CORE_ADDRESS:?}"
MACHINE_ID=$(cat /etc/machine-id 2>/dev/null || hostname)
BODY=$(printf '{"machine_id":"%s","address":"%s","hostname":"%s"}' "$MACHINE_ID" "$CORE_ADDRESS" "$(hostname)")

# 백이 아직 안 떠 있을 수 있으므로 재시도 (최대 약 5분)
i=0
until RESP=$(curl -fsS --max-time 30 -X POST "$CORE_JOIN_URL" -H "X-Join-Token: $CORE_JOIN_TOKEN" \
              -H 'Content-Type: application/json' -d "$BODY"); do
  i=$((i + 1)); [ "$i" -ge 30 ] && { echo "connect failed" >&2; exit 1; }
  sleep 10
done

field() { printf '%s' "$RESP" | python3 -c "import json,sys; print(json.load(sys.stdin)['$1'])"; }
umask 077
printf 'KWS_EVENTS_URL=%s\nKWS_CALLBACK_URL=%s\nKWS_CORE_TOKEN=%s\nCORE_ID=%s\n' \
  "$(field events_url)" "$(field callback_url)" "$(field core_token)" "$(field core_id)" > "$HOOK_ENV"
echo "connected: core_id=$(field core_id) result=$(field result)"
