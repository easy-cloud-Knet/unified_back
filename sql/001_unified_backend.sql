-- =====================================================================
-- 운영 DB 마이그레이션: 기존 WEB-BE web_backend 에 통합 백엔드용 컬럼·테이블 추가
-- 적용 대상: web_backend (기존 데이터 유지). 여러 번 실행해도 안전하지 않으므로 1회만 실행.
-- =====================================================================
USE web_backend;

ALTER TABLE virtual_machines
  ADD COLUMN state ENUM('creating','running','stopped','deleting','deleted','failed') NOT NULL DEFAULT 'running',
  ADD COLUMN current_job_id CHAR(26) NULL,
  ADD COLUMN error VARCHAR(1000) NULL,
  ADD COLUMN core_id VARCHAR(32) NULL,
  MODIFY COLUMN is_public BOOLEAN NOT NULL DEFAULT FALSE;

CREATE TABLE IF NOT EXISTS vm_jobs (
  id            CHAR(26)    PRIMARY KEY,           -- ULID, Celery task_id 와 같음
  vm_uuid       CHAR(36)    NOT NULL,
  op            ENUM('create','delete','start','shutdown','snapshot') NOT NULL,
  state         ENUM('queued','running','succeeded','failed','compensating') NOT NULL DEFAULT 'queued',
  step          VARCHAR(32) NULL,
  checkpoint    JSON        NULL,
  core_id       VARCHAR(32) NOT NULL,
  attempts      INT         NOT NULL DEFAULT 0,
  enqueue_count INT         NOT NULL DEFAULT 0,
  error         VARCHAR(1000) NULL,
  requested_by  CHAR(36)    NOT NULL,
  created_at    DATETIME(3) NOT NULL,
  updated_at    DATETIME(3) NOT NULL,
  INDEX idx_vm_jobs_vm (vm_uuid, created_at),
  INDEX idx_vm_jobs_state (state, updated_at)
);

CREATE TABLE IF NOT EXISTS core_hosts (
  id                VARCHAR(32) PRIMARY KEY,
  idx               INT NOT NULL UNIQUE,            -- core_base.inst_loc.core 값
  address           VARCHAR(64) NOT NULL,
  is_alive          BOOLEAN NOT NULL DEFAULT FALSE,
  fail_count        INT NOT NULL DEFAULT 0,
  total_vcpu        INT NULL,
  total_mem_gib     INT NULL,
  total_disk_gib    INT NULL,
  reserved_vcpu     INT NOT NULL DEFAULT 0,
  reserved_mem_gib  INT NOT NULL DEFAULT 0,
  reserved_disk_gib INT NOT NULL DEFAULT 0,
  last_seen_at      DATETIME(3) NULL
);

-- 기존 VM의 core_id 채우기: inst_loc.core(인덱스) → CORES 순서의 core_id
-- (CORES=core1=...,core2=... 이면 0→core1, 1→core2). 예시:
-- UPDATE web_backend.virtual_machines vm JOIN core_base.inst_loc loc ON loc.uuid = vm.vm_id
--    SET vm.core_id = CONCAT('core', loc.core + 1);

-- 기존 VM 예약량 반영 (core_hosts 행이 생긴 뒤, 즉 api 최초 기동 후 실행):
-- UPDATE core_hosts h JOIN (
--   SELECT vm.core_id, SUM(t.vcpu) v, SUM(t.ram) m, SUM(t.disk) d
--     FROM web_backend.virtual_machines vm JOIN core_base.InstanceType t ON t.id = vm.instance_type
--    WHERE vm.state <> 'deleted' GROUP BY vm.core_id) r ON r.core_id = h.id
--    SET h.reserved_vcpu = r.v, h.reserved_mem_gib = r.m, h.reserved_disk_gib = r.d;
