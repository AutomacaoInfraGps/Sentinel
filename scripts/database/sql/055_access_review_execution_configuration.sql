\set ON_ERROR_STOP on
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';
DO $$
BEGIN
    IF (current_database() <> 'sentinel' AND current_database() !~
        '^sentinel_access_review_config_rehearsal_[0-9]{8}_[0-9]{6}_[0-9]{3}$')
       OR inet_server_port() IS DISTINCT FROM 5433
       OR replace(current_setting('data_directory'), chr(92), '/') <> 'E:/Sentinel/PostgreSQL/data'
       OR to_regclass('operacional.access_review_configuration_runtime') IS NULL
    THEN RAISE EXCEPTION 'Instancia ou schema divergente. Migracao cancelada.';
    END IF;
END $$;
SET LOCAL ROLE sentinel_owner;
CREATE TABLE operacional.access_review_execution_configuration (
    execution_id text PRIMARY KEY CHECK (execution_id ~ '^[0-9a-f]{32}$'),
    version smallint NOT NULL CHECK (version=1),
    origem_revisao bigint NOT NULL CHECK (origem_revisao>0),
    estado jsonb NOT NULL CHECK (jsonb_typeof(estado)='object'),
    criado_em timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP
);
REVOKE ALL ON operacional.access_review_execution_configuration FROM PUBLIC, sentinel_reader, sentinel_api;
GRANT SELECT, INSERT ON operacional.access_review_execution_configuration TO sentinel_collector;
COMMIT;
