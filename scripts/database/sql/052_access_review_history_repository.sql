\set ON_ERROR_STOP on
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';
DO $$
BEGIN
    IF (current_database() <> 'sentinel' AND current_database() !~
        '^sentinel_access_review_rehearsal_[0-9]{8}_[0-9]{6}_[0-9]{3}$')
       OR inet_server_port() IS DISTINCT FROM 5433
       OR replace(current_setting('data_directory'), chr(92), '/') <> 'E:/Sentinel/PostgreSQL/data'
    THEN RAISE EXCEPTION 'Instancia divergente. Migracao cancelada.';
    END IF;
END $$;
SET LOCAL ROLE sentinel_owner;
CREATE TABLE operacional.access_review_history_runtime (
    id smallint PRIMARY KEY CHECK (id=1),
    version smallint NOT NULL CHECK (version=1),
    revisao bigint NOT NULL DEFAULT 1 CHECK (revisao>0),
    last_admission_order bigint NOT NULL CHECK (last_admission_order>=0),
    digest_inicial varchar(64) NOT NULL CHECK (digest_inicial ~ '^[0-9a-f]{64}$'),
    criado_em timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE operacional.access_review_jobs (
    id text COLLATE "C" PRIMARY KEY,
    admission_order bigint NOT NULL UNIQUE CHECK (admission_order>0),
    created double precision NOT NULL CHECK (created>=0 AND created<253402300800),
    state text COLLATE "C" NOT NULL CHECK (state IN ('queued','running','completed','failed')),
    payload text NOT NULL CHECK (jsonb_typeof(payload::jsonb)='object')
);
CREATE INDEX access_review_jobs_pending ON operacional.access_review_jobs(state,created,admission_order);
CREATE TABLE operacional.access_review_executions (
    execution_id text COLLATE "C" PRIMARY KEY,
    occurred_at text COLLATE "C" NOT NULL,
    status text COLLATE "C" NOT NULL CHECK (status IN ('SUCESSO','FALHA')),
    payload_json text NOT NULL CHECK (jsonb_typeof(payload_json::jsonb)='object'),
    created_at text COLLATE "C" NOT NULL
);
CREATE INDEX access_review_executions_occurred ON operacional.access_review_executions(occurred_at);
REVOKE ALL ON operacional.access_review_history_runtime, operacional.access_review_jobs,
    operacional.access_review_executions FROM PUBLIC, sentinel_reader, sentinel_api;
GRANT SELECT, INSERT ON operacional.access_review_history_runtime, operacional.access_review_jobs,
    operacional.access_review_executions TO sentinel_collector;
GRANT UPDATE (revisao,last_admission_order) ON operacional.access_review_history_runtime TO sentinel_collector;
GRANT UPDATE (state,payload) ON operacional.access_review_jobs TO sentinel_collector;
GRANT DELETE ON operacional.access_review_jobs, operacional.access_review_executions TO sentinel_collector;
COMMIT;
