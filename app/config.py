"""환경 변수 기반 설정. 모든 프로세스(api, api-internal, worker, beat)가 같은 Settings를 쓴다."""
from __future__ import annotations

from functools import cached_property

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # --- DB ---
    database_backend: str = "sqlite:///./web_backend.db"
    database_core_base: str = "sqlite:///./core_base.db"
    database_guacamole: str = "sqlite:///./guacamole.db"
    db_echo: bool = False

    # --- Redis / Celery ---
    redis_url: str = "redis://localhost:6379/0"
    celery_broker_url: str = "redis://localhost:6379/1"
    timezone: str = "Asia/Seoul"

    # --- 인증 ---
    jwt_secret: str = "change-me"
    jwt_refresh_secret: str = "change-me-too"
    access_token_hours: int = 6
    refresh_token_days: int = 7

    # --- Core / 인프라 ---
    # Core 목록의 원천은 DB(core_hosts). CORES 는 connect API 이전에 설치된 Core를 미리 등록할 때만 쓴다.
    cores: str = ""                              # "core1=10.0.0.5:8080,core2=10.0.0.6:8080"
    core_join_token: str = ""                    # Core 설치 시 입력하는 가입 토큰 (join-info 로 출력)
    internal_public_url: str = "http://127.0.0.1:8001"   # Core가 접근할 api-internal 주소
    core_connect_timeout: float = 3.0
    cms_host: str = "localhost:8080"
    cms_timeout: float = 10.0
    guac_base_url: str = "http://localhost:8080/guacamole"
    guac_public_url: str = "https://doddle.kr/connect/"
    guac_timeout: float = 5.0
    core_event_token: str = ""                   # 빈 값이면 내부 API 토큰 검사 생략 (개발용)
    vcpu_overcommit: float = 1.0
    core_sync_interval: int = 30                 # beat 상태 확인 주기(초). 3회 연속 실패하면 끊김
    vm_sync_interval: int = 60

    # --- VM 기본 사용자 (Core cloud-init) ---
    vm_default_user: str = "doddle"
    vm_default_groups: str = "wheel"
    vm_default_password: str = "change-me"

    # --- 관리자 ---
    admin_emails: str = ""                       # 쉼표 구분. 관리자 API 권한 + Core 알림 수신

    # --- HTTP ---
    cors_origins: str = "https://doddle.kr,https://k-net.kr"

    # --- SMTP ---
    smtp_server: str = "smtp.example.com"
    smtp_port: int = 587
    sender_email: str = ""
    sender_password: str = ""

    @cached_property
    def core_endpoints(self) -> dict[str, str]:
        """`CORES` 문자열을 {core_id: "host:port"}로 파싱한다. 순서가 inst_loc.core 인덱스가 된다."""
        result: dict[str, str] = {}
        for i, item in enumerate(filter(None, (p.strip() for p in self.cores.split(",")))):
            if "=" in item:
                core_id, address = item.split("=", 1)
            else:
                core_id, address = f"core{i + 1}", item
            result[core_id.strip()] = address.strip()
        return result

    @property
    def admin_email_list(self) -> list[str]:
        return [e.strip().lower() for e in self.admin_emails.split(",") if e.strip()]

    @property
    def core_join_url(self) -> str:
        return f"{self.internal_public_url.rstrip('/')}/internal/cores/connect"

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]
