\set ON_ERROR_STOP on
BEGIN;
SET LOCAL lock_timeout='3s';
SET LOCAL statement_timeout='30s';
DO $$
BEGIN
    IF current_database() !~ '^sentinel_alertad_v1_runtime_[0-9]{8}_[0-9]{6}_[0-9]{3}$'
       OR inet_server_port() IS DISTINCT FROM 5433
       OR replace(current_setting('data_directory'),chr(92),'/') <> 'E:/Sentinel/PostgreSQL/data'
    THEN RAISE EXCEPTION 'Worker permitido somente no novo isolado Sentinel.';
    END IF;
END $$;
SET LOCAL ROLE sentinel_owner;
CREATE TABLE operacional.alertad_v1_worker_fence (
    id smallint PRIMARY KEY CHECK (id=1),
    epoch bigint NOT NULL CHECK (epoch>=0),
    owner_pid integer
);
INSERT INTO operacional.alertad_v1_worker_fence VALUES (1,0,NULL);
REVOKE ALL ON operacional.alertad_v1_worker_fence FROM PUBLIC,sentinel_reader,sentinel_api;
GRANT SELECT ON operacional.alertad_v1_worker_fence TO sentinel_collector;
GRANT UPDATE (epoch,owner_pid) ON operacional.alertad_v1_worker_fence TO sentinel_collector;
COMMIT;
