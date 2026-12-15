\set ON_ERROR_STOP on
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';
DO $$
BEGIN
    IF current_database() <> 'sentinel'
       OR inet_server_port() IS DISTINCT FROM 5433
       OR replace(current_setting('data_directory'), chr(92), '/') <> 'E:/Sentinel/PostgreSQL/data'
    THEN
        RAISE EXCEPTION 'Instancia divergente. Migracao cancelada.';
    END IF;
END
$$;
SET LOCAL ROLE sentinel_owner;
CREATE TABLE operacional.vm_runtime_ativacao (
    id smallint PRIMARY KEY CHECK (id=1),
    version smallint NOT NULL CHECK (version=1),
    digest_inicial char(64) NOT NULL CHECK (digest_inicial ~ '^[0-9a-f]{64}$'),
    ativado_em timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP
);
REVOKE ALL ON operacional.vm_runtime_ativacao FROM PUBLIC, sentinel_reader, sentinel_api;
GRANT SELECT, INSERT ON operacional.vm_runtime_ativacao TO sentinel_collector;
-- No activation row: only a reviewed atomic migration may authorize the backend.
COMMIT;
