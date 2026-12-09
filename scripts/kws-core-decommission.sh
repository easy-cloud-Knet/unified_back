#!/bin/sh
# Core 호스트용: Core 삭제(언인스톨) 과정에서 백에 삭제를 요청한다 (07-core-lifecycle.md 5장, 회의 결정 3).
# 백은 이 Core를 새 VM 배치에서 빼고 관리자에게 "VM 삭제 / 마이그레이션" 선택을 요청한다.
# 사용: kws-core-decommission.sh [사유]
set -eu
. /etc/kws/hook.env
URL="${KWS_EVENTS_URL%/core-events}/cores/decommission"
REASON=$(printf '%s' "${1:-uninstall}" | sed 's/"/\\"/g')
curl -fsS --max-time 10 -X POST "$URL" -H "X-Core-Token: $KWS_CORE_TOKEN" \
  -H 'Content-Type: application/json' -d "{\"reason\":\"$REASON\"}"
echo
