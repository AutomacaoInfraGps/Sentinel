\set ON_ERROR_STOP on
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';
DO $$
BEGIN
    IF (current_database() <> 'sentinel' AND current_database() !~
        '^sentinel_switch_jobs_rehearsal_[0-9]{8}_[0-9]{6}_[0-9]{3}$' AND current_database() !~
        '^sentinel_restorecheck_[0-9]{8}_[0-9]{12}$')
       OR inet_server_port() IS DISTINCT FROM 5433
       OR replace(current_setting('data_directory'), chr(92), '/') <> 'E:/Sentinel/PostgreSQL/data'
    THEN RAISE EXCEPTION 'Instancia divergente. Migracao cancelada.';
    END IF;
END $$;
SET LOCAL ROLE sentinel_owner;
CREATE TABLE operacional.switch_update_jobs_runtime (
    id smallint PRIMARY KEY CHECK (id=1),
    version smallint NOT NULL CHECK (version=1),
    revisao bigint NOT NULL DEFAULT 1 CHECK (revisao>0),
    last_attempt_id bigint NOT NULL CHECK (last_attempt_id>=0),
    digest_inicial varchar(64) NOT NULL CHECK (digest_inicial ~ '^[0-9a-f]{64}$'),
    criado_em timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE FUNCTION operacional.next_switch_update_attempt_id() RETURNS bigint
LANGUAGE sql VOLATILE SET search_path = pg_catalog AS $$
    UPDATE operacional.switch_update_jobs_runtime
    SET last_attempt_id=last_attempt_id+1
    WHERE id=1 AND last_attempt_id<9223372036854775807
    RETURNING last_attempt_id
$$;
CREATE TABLE operacional.switch_update_jobs (
    id text COLLATE "C" PRIMARY KEY,
    owner text COLLATE "C" NOT NULL,
    created_at_utc text COLLATE "C" NOT NULL,
    scheduled_at_utc text COLLATE "C" NOT NULL,
    timezone_name text COLLATE "C" NOT NULL,
    status text COLLATE "C" NOT NULL CHECK (status IN ('scheduled','running','needs_review','completed','failed','cancelled','reviewed')),
    url text COLLATE "C" NOT NULL,
    host text COLLATE "C" NOT NULL,
    username_ref text COLLATE "C" CHECK (username_ref IS NULL OR username_ref='sentinel/switch-updates/job/'||id||'/username'),
    credential_ref text COLLATE "C" CHECK (credential_ref IS NULL OR credential_ref='sentinel/switch-updates/job/'||id||'/password'),
    firmware_path text COLLATE "C",
    original_name text COLLATE "C" NOT NULL,
    firmware_sha256 text COLLATE "C" NOT NULL,
    expected_model text COLLATE "C" NOT NULL,
    expected_version text COLLATE "C" NOT NULL,
    current_version_at_creation text COLLATE "C" NOT NULL,
    confirmed_decision text COLLATE "C" NOT NULL,
    stage text COLLATE "C" NOT NULL,
    percent integer NOT NULL DEFAULT 0 CHECK (percent BETWEEN 0 AND 100),
    message text COLLATE "C" NOT NULL,
    error text COLLATE "C",
    started_at_utc text COLLATE "C",
    finished_at_utc text COLLATE "C",
    log_relative_path text COLLATE "C",
    result_code text COLLATE "C",
    attempt_count integer NOT NULL DEFAULT 0 CHECK (attempt_count>=0),
    max_attempts integer NOT NULL DEFAULT 1 CHECK (max_attempts BETWEEN 1 AND 5 AND attempt_count<=max_attempts),
    switch_name text COLLATE "C" NOT NULL DEFAULT '',
    regional text COLLATE "C" NOT NULL DEFAULT '',
    ip_address text COLLATE "C" NOT NULL DEFAULT '',
    is_core integer NOT NULL DEFAULT 0 CHECK (is_core IN (0,1)),
    scheduled_day_brasilia text COLLATE "C" NOT NULL DEFAULT ''
);
CREATE INDEX switch_update_jobs_due ON operacional.switch_update_jobs(status,scheduled_at_utc);
CREATE INDEX switch_update_jobs_regional_day ON operacional.switch_update_jobs(regional,scheduled_day_brasilia,status,is_core);
CREATE UNIQUE INDEX switch_update_jobs_active_host ON operacional.switch_update_jobs(host)
    WHERE status IN ('scheduled','running','needs_review');
CREATE TABLE operacional.switch_update_job_attempts (
    id bigint PRIMARY KEY DEFAULT operacional.next_switch_update_attempt_id() CHECK (id>0),
    schedule_id text COLLATE "C" NOT NULL REFERENCES operacional.switch_update_jobs(id) ON DELETE RESTRICT,
    attempt_number integer NOT NULL CHECK (attempt_number>0),
    started_at_utc text COLLATE "C" NOT NULL,
    finished_at_utc text COLLATE "C",
    status text COLLATE "C" NOT NULL CHECK (status IN ('scheduled','running','needs_review','completed','failed','cancelled','reviewed')),
    result_code text COLLATE "C",
    message text COLLATE "C",
    log_relative_path text COLLATE "C",
    UNIQUE(schedule_id,attempt_number)
);
CREATE TABLE operacional.switch_update_firmware_drafts (
    id text COLLATE "C" PRIMARY KEY,
    owner text COLLATE "C" NOT NULL,
    created_at_utc text COLLATE "C" NOT NULL,
    expires_at_utc text COLLATE "C" NOT NULL,
    url text COLLATE "C" NOT NULL,
    host text COLLATE "C" NOT NULL,
    firmware_path text COLLATE "C" NOT NULL,
    original_name text COLLATE "C" NOT NULL,
    firmware_sha256 text COLLATE "C" NOT NULL,
    expected_model text COLLATE "C" NOT NULL,
    expected_version text COLLATE "C" NOT NULL,
    current_model text COLLATE "C" NOT NULL,
    current_version text COLLATE "C" NOT NULL,
    decision text COLLATE "C" NOT NULL
);
CREATE INDEX switch_update_firmware_drafts_expiry ON operacional.switch_update_firmware_drafts(expires_at_utc);
REVOKE ALL ON operacional.switch_update_jobs_runtime, operacional.switch_update_jobs,
    operacional.switch_update_job_attempts, operacional.switch_update_firmware_drafts
    FROM PUBLIC, sentinel_reader, sentinel_api;
REVOKE ALL ON FUNCTION operacional.next_switch_update_attempt_id() FROM PUBLIC, sentinel_reader, sentinel_api;
GRANT EXECUTE ON FUNCTION operacional.next_switch_update_attempt_id() TO sentinel_collector;
GRANT SELECT, INSERT ON operacional.switch_update_jobs_runtime, operacional.switch_update_jobs,
    operacional.switch_update_job_attempts, operacional.switch_update_firmware_drafts TO sentinel_collector;
GRANT UPDATE (scheduled_at_utc,status,stage,percent,message,error,started_at_utc,finished_at_utc,
    log_relative_path,result_code,attempt_count,max_attempts,firmware_path,credential_ref,scheduled_day_brasilia)
    ON operacional.switch_update_jobs TO sentinel_collector;
GRANT UPDATE (started_at_utc,finished_at_utc,status,result_code,message,log_relative_path)
    ON operacional.switch_update_job_attempts TO sentinel_collector;
GRANT UPDATE (revisao,last_attempt_id) ON operacional.switch_update_jobs_runtime TO sentinel_collector;
GRANT DELETE ON operacional.switch_update_firmware_drafts TO sentinel_collector;
COMMIT;
