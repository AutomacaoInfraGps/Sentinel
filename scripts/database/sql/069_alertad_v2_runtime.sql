\set ON_ERROR_STOP on
BEGIN;
SET LOCAL lock_timeout='3s';
SET LOCAL statement_timeout='30s';
DO $$
BEGIN
    IF current_database() !~ '^sentinel_alertad_v2_runtime_[0-9]{8}_[0-9]{6}_[0-9]{3}$'
       OR current_user<>'sentinel_admin' OR inet_server_port() IS DISTINCT FROM 5433
       OR replace(current_setting('data_directory'),chr(92),'/')<>'E:/Sentinel/PostgreSQL/data'
    THEN RAISE EXCEPTION 'Runtime V2 permitido somente na nova copia isolada Sentinel.'; END IF;
END $$;
SET LOCAL ROLE sentinel_owner;
CREATE TABLE operacional.alertad_v2_worker_fence (
    id integer PRIMARY KEY CHECK(id=1),version integer NOT NULL CHECK(version=1),
    epoch bigint NOT NULL CHECK(epoch>=0),owner_pid integer,
    scope_revision bigint REFERENCES operacional.alertad_v2_scope_versions(revision),
    CHECK(owner_pid IS NULL OR (owner_pid>0 AND scope_revision IS NOT NULL))
);
INSERT INTO operacional.alertad_v2_worker_fence VALUES (1,1,0,NULL,NULL);
REVOKE ALL ON operacional.alertad_v2_worker_fence FROM PUBLIC,sentinel_reader,sentinel_api;
GRANT SELECT,UPDATE ON operacional.alertad_v2_worker_fence TO sentinel_collector;
GRANT UPDATE ON operacional.alertad_v2_capture_capture_streams TO sentinel_collector;
GRANT UPDATE(payload_json) ON operacional.alertad_v2_capture_capture_events TO sentinel_collector;
GRANT DELETE ON operacional.alertad_v2_effects_event_details TO sentinel_collector;
CREATE TABLE operacional.alertad_v2_retention_progress (
    id integer PRIMARY KEY CHECK(id=1), version integer NOT NULL CHECK(version=1),
    raw_cursor bigint NOT NULL CHECK(raw_cursor>=0), raw_upper bigint NOT NULL CHECK(raw_upper>=0),
    details_cursor bigint NOT NULL CHECK(details_cursor>=0), details_upper bigint NOT NULL CHECK(details_upper>=0),
    raw_cutoff text COLLATE "C" NOT NULL, details_cutoff text COLLATE "C" NOT NULL,
    raw_done bigint NOT NULL CHECK(raw_done IN (0,1)), details_done bigint NOT NULL CHECK(details_done IN (0,1)),
    raw_total bigint NOT NULL CHECK(raw_total>=0), details_total bigint NOT NULL CHECK(details_total>=0),
    next_sweep text COLLATE "C", raw_days bigint NOT NULL CHECK(raw_days BETWEEN 1 AND 365),
    authentication_days bigint NOT NULL CHECK(authentication_days BETWEEN raw_days AND 365),last_success_utc text COLLATE "C"
);
REVOKE ALL ON operacional.alertad_v2_retention_progress FROM PUBLIC,sentinel_reader,sentinel_api;
GRANT SELECT,INSERT,UPDATE ON operacional.alertad_v2_retention_progress TO sentinel_collector;
COMMIT;
