#!/bin/sh
# /etc/libvirt/hooks/qemu (Core 호스트). 새 형식으로 api-internal 에 이벤트를 보낸다.
# 설정: /etc/kws/hook.env (KWS_EVENTS_URL, KWS_CORE_TOKEN, CORE_ID)
# 실패하면 spool 에 남기고, 다음 실행 때 재전송한다. VM 시작을 막지 않도록 항상 exit 0.
[ -f /etc/kws/hook.env ] && . /etc/kws/hook.env
SPOOL=/var/spool/kws/events
mkdir -p "$(dirname "$SPOOL")"
UUID=$(sed -n 's:.*<uuid>\(.*\)</uuid>.*:\1:p' | head -n1)
TS=$(date +%s)

send() { # $1 uuid $2 event $3 sub $4 ts
  curl -fsS --max-time 2 -X POST "$KWS_EVENTS_URL" \
    -H "X-Core-Token: $KWS_CORE_TOKEN" -H 'Content-Type: application/json' \
    -d "{\"uuid\":\"$1\",\"event\":\"$2\",\"sub\":\"$3\",\"ts\":$4,\"core_id\":\"$CORE_ID\"}" >/dev/null
}

# 밀린 이벤트 재전송
if [ -s "$SPOOL" ]; then
  mv "$SPOOL" "$SPOOL.retry" 2>/dev/null
  while read -r u e s t; do send "$u" "$e" "$s" "$t" || echo "$u $e $s $t" >> "$SPOOL"; done < "$SPOOL.retry"
  rm -f "$SPOOL.retry"
fi

if [ -n "$UUID" ]; then
  send "$UUID" "$2" "$3" "$TS" || echo "$UUID $2 $3 $TS" >> "$SPOOL"
fi
exit 0
