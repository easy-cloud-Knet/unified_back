#!/usr/bin/env bash
# 로컬에서 GitHub Environment 에 등록된 secret·variable 이름을 deploy/env.toml 과 대조한다 (값은 읽지 않음).
# 필요: gh CLI 로그인, 저장소 admin 권한 (secret 이름 목록 조회).
#   scripts/env-status.sh [dev|production] [owner/repo]
set -euo pipefail
ENV_NAME="${1:-dev}"
REPO="${2:-$(git remote get-url origin | sed -E 's#(git@github.com:|https://github.com/)##; s#\.git$##')}"
names() { gh api --paginate "repos/$REPO/environments/$ENV_NAME/$1" --jq ".$1[].name" 2>/dev/null || true; }
# 이름만 알면 되므로 값 자리에 "1" 을 넣어 envctl report 에 넘긴다 (var 는 실제 값을 가져온다)
SECRETS_JSON=$(names secrets | python3 -c 'import json,sys; print(json.dumps({l.strip(): "1" for l in sys.stdin if l.strip()}))')
VARS_JSON=$(gh api --paginate "repos/$REPO/environments/$ENV_NAME/variables" \
  --jq '[.variables[] | {key: .name, value: .value}] | from_entries' 2>/dev/null || echo '{}')
export SECRETS_JSON VARS_JSON
exec python3 "$(dirname "$0")/envctl.py" report --env "$ENV_NAME"
