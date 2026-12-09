-- 로컬 docker-compose 전용 초기화 (운영에 실행하지 말 것)
-- 데이터베이스 생성
CREATE DATABASE IF NOT EXISTS web_backend
CHARACTER SET utf8mb4
COLLATE utf8mb4_general_ci;
USE web_backend;

-- users 테이블 생성
CREATE TABLE IF NOT EXISTS users (
    id CHAR(36) PRIMARY KEY, -- UUID를 저장할 CHAR(36) 형식
    username VARCHAR(50) NOT NULL UNIQUE,
    email VARCHAR(100) NOT NULL UNIQUE,
    password VARCHAR(255) NOT NULL, -- 비밀번호는 해시된 값 저장
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
);

-- 가상머신 정보 저장 테이블
CREATE TABLE IF NOT EXISTS virtual_machines (
    vm_id CHAR(36) PRIMARY KEY, -- UUID 저장
    owner_id CHAR(36) NOT NULL, -- 소유자 (users 테이블과 연결)
    vm_name VARCHAR(100) NOT NULL,
    is_public BOOLEAN NOT NULL,
    instance_type INT NOT NULL,
    os INT NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    FOREIGN KEY (owner_id) REFERENCES users(id) ON DELETE CASCADE
);

-- 가상머신 공유 사용자 테이블 (Many-to-Many 관계)
CREATE TABLE IF NOT EXISTS vm_shared_users (
    id INT AUTO_INCREMENT KEY,
    vm_id CHAR(36) NOT NULL,
    user_id CHAR(36) NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    status ENUM('pending', 'accepted', 'rejected') DEFAULT 'pending',
    FOREIGN KEY (vm_id) REFERENCES virtual_machines(vm_id) ON DELETE CASCADE,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS verification_codes (
    id INT AUTO_INCREMENT PRIMARY KEY,
    email VARCHAR(255) NOT NULL,
    code VARCHAR(6) NOT NULL,
    expires_at DATETIME NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (email)  -- 한 번에 하나의 인증 코드만 유지
);

-- 관리자 변경 요청 테이블
CREATE TABLE IF NOT EXISTS vm_admin_change_requests (
    id INT AUTO_INCREMENT PRIMARY KEY,
    vm_id CHAR(36) NOT NULL,
    old_admin_id CHAR(36) NOT NULL,
    new_admin_id CHAR(36) NOT NULL,
    status ENUM('pending', 'verified', 'rejected') DEFAULT 'pending',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (vm_id) REFERENCES virtual_machines(vm_id) ON DELETE CASCADE,
    FOREIGN KEY (old_admin_id) REFERENCES users(id) ON DELETE CASCADE,
    FOREIGN KEY (new_admin_id) REFERENCES users(id) ON DELETE CASCADE
);



-- 인덱스 추가 (검색 성능 개선)
CREATE INDEX idx_users_username ON users(username);
CREATE INDEX idx_users_email ON users(email);
CREATE INDEX idx_virtual_machines_owner ON virtual_machines(owner_id);
CREATE INDEX idx_vm_shared_users_vm ON vm_shared_users(vm_id);
CREATE INDEX idx_vm_shared_users_user ON vm_shared_users(user_id);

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

-- ---- 002_core_lifecycle.sql ----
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



-- ===========================================
-- KWS_Control Integration Test DB Init
-- ===========================================

-- ---- core_base database ----
CREATE DATABASE IF NOT EXISTS core_base;
USE core_base;

CREATE TABLE IF NOT EXISTS subnet (
    id INT PRIMARY KEY,
    last_subnet VARCHAR(64) NOT NULL
);
INSERT INTO subnet (id, last_subnet) VALUES (1, '10.0.0.1');

CREATE TABLE IF NOT EXISTS inst_info (
    uuid VARCHAR(128) PRIMARY KEY,
    inst_ip VARCHAR(64),
    guac_pass VARCHAR(256),
    inst_mem INT,
    inst_vcpu INT,
    inst_disk INT
);

CREATE TABLE IF NOT EXISTS inst_loc (
    uuid VARCHAR(128) PRIMARY KEY,
    core INT
);

-- ---- guacamole_db database ----
CREATE DATABASE IF NOT EXISTS guacamole_db;
USE guacamole_db;

CREATE TABLE IF NOT EXISTS guacamole_entity (
    entity_id     INT(11)      NOT NULL AUTO_INCREMENT,
    name          VARCHAR(128) NOT NULL,
    type          ENUM('USER') NOT NULL,
    PRIMARY KEY (entity_id),
    UNIQUE KEY UK_guacamole_entity_name_scope (type, name)
);

CREATE TABLE IF NOT EXISTS guacamole_user (
    user_id                 INT(11)      NOT NULL AUTO_INCREMENT,
    entity_id               INT(11)      NOT NULL,
    password_hash           BINARY(32)   NOT NULL,
    password_salt           BINARY(32),
    password_date           DATETIME     NOT NULL,
    full_name               VARCHAR(256),
    PRIMARY KEY (user_id),
    UNIQUE KEY UK_guacamole_user_single_entity (entity_id),
    CONSTRAINT FK_guacamole_user_entity
        FOREIGN KEY (entity_id)
        REFERENCES guacamole_entity (entity_id)
        ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS guacamole_connection (
    connection_id               INT(11)      NOT NULL AUTO_INCREMENT,
    connection_name             VARCHAR(128) NOT NULL,
    protocol                    VARCHAR(32)  NOT NULL,
    PRIMARY KEY (connection_id)
);

CREATE TABLE IF NOT EXISTS guacamole_connection_parameter (
    connection_id    INT(11)       NOT NULL,
    parameter_name   VARCHAR(128)  NOT NULL,
    parameter_value  VARCHAR(4096) NOT NULL,
    PRIMARY KEY (connection_id, parameter_name),
    CONSTRAINT FK_guacamole_connection_parameter_connection
        FOREIGN KEY (connection_id)
        REFERENCES guacamole_connection (connection_id)
        ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS guacamole_connection_permission (
    entity_id      INT(11) NOT NULL,
    connection_id  INT(11) NOT NULL,
    permission     ENUM('READ') NOT NULL,
    PRIMARY KEY (entity_id, connection_id, permission),
    CONSTRAINT FK_guacamole_connection_permission_entity
        FOREIGN KEY (entity_id)
        REFERENCES guacamole_entity (entity_id)
        ON DELETE CASCADE,
    CONSTRAINT FK_guacamole_connection_permission_connection
        FOREIGN KEY (connection_id)
        REFERENCES guacamole_connection (connection_id)
        ON DELETE CASCADE
);

USE core_base;
CREATE TABLE IF NOT EXISTS InstanceType (
    id INT PRIMARY KEY, typename VARCHAR(64) NOT NULL, vcpu INT NOT NULL, ram INT NOT NULL, disk INT NOT NULL
);
CREATE TABLE IF NOT EXISTS os (id INT PRIMARY KEY, name VARCHAR(128) NOT NULL);
INSERT IGNORE INTO InstanceType (id, typename, vcpu, ram, disk) VALUES (1, 'small', 2, 4, 20), (2, 'medium', 4, 8, 40);
INSERT IGNORE INTO os (id, name) VALUES (1, 'ubuntu-24.04.qcow2');
