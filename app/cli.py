"""운영 명령. `docker compose run --rm api join-info` 또는 `uv run python -m app.cli join-info`."""
from __future__ import annotations

import sys

from app.config import Settings


def join_info(settings: Settings) -> int:
    """회의 결정 1: 백 설치 시 Core가 요청을 보낼 API 주소를 돌려준다. Core 설치 때 이 두 값을 입력한다."""
    if not settings.core_join_token:
        print("CORE_JOIN_TOKEN 이 비어 있습니다. .env 에 넣고 다시 실행하세요 (예: openssl rand -hex 32).",
              file=sys.stderr)
        return 1
    print(f"CORE_JOIN_URL={settings.core_join_url}")
    print(f"CORE_JOIN_TOKEN={settings.core_join_token}")
    return 0


COMMANDS = {"join-info": join_info}


def main(argv: list[str]) -> int:
    if not argv or argv[0] not in COMMANDS:
        print(f"usage: python -m app.cli <{'|'.join(COMMANDS)}>", file=sys.stderr)
        return 2
    return COMMANDS[argv[0]](Settings())


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
