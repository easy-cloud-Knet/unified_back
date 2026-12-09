-- =====================================================================
-- 운영 DB 마이그레이션 2: Core 수명주기 (docs/07-core-lifecycle.md)
-- 적용 대상: web_backend. 001 적용 뒤 1회 실행.
-- =====================================================================
USE web_backend;

ALTER TABLE virtual_machines
  MODIFY COLUMN state ENUM('creating','running','stopped','deleting','deleted','failed','disconnected')
    NOT NULL DEFAULT 'running';

ALTER TABLE core_hosts
  ADD COLUMN status ENUM('active','disconnected','decommissioning','removed') NOT NULL DEFAULT 'active',
  ADD COLUMN machine_id VARCHAR(64) NULL UNIQUE,          -- Core 호스트 /etc/machine-id
  ADD COLUMN hostname VARCHAR(255) NULL,
  ADD COLUMN token_hash CHAR(64) NULL,                    -- Core 토큰 SHA-256
  ADD COLUMN connected_at DATETIME(3) NULL,
  ADD COLUMN disconnected_at DATETIME(3) NULL,
  ADD COLUMN decommission_requested_at DATETIME(3) NULL,
  ADD COLUMN decommission_requested_by VARCHAR(36) NULL,  -- 'core' 또는 관리자 user id
  ADD COLUMN decommission_reason VARCHAR(255) NULL,
  ADD INDEX idx_core_hosts_token (token_hash);

-- 기존 Core(CORES 로 등록된 것)는 status=active, machine_id NULL 로 남는다.
-- 각 Core 호스트에서 scripts/kws-core-connect.sh --install 을 실행하면 같은 주소의 Core를 이어받는다 (result=adopted).
