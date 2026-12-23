\set ON_ERROR_STOP on
BEGIN;
SET LOCAL lock_timeout='5s';
SET LOCAL statement_timeout='30s';
DO $$
BEGIN
    IF (current_database()<>'sentinel' AND current_database() !~
        '^sentinel_access_review_config_rehearsal_[0-9]{8}_[0-9]{6}_[0-9]{3}$')
       OR inet_server_port() IS DISTINCT FROM 5433
       OR replace(current_setting('data_directory'),chr(92),'/')<>'E:/Sentinel/PostgreSQL/data'
       OR to_regclass('operacional.access_review_jobs') IS NULL
       OR to_regclass('operacional.access_review_executions') IS NULL
       OR NOT EXISTS (SELECT 1 FROM pg_attribute WHERE attrelid=
           to_regclass('operacional.access_review_execution_configuration') AND attname='origem_tipo' AND NOT attisdropped)
    THEN RAISE EXCEPTION 'Instancia ou schema divergente. Migracao cancelada.';
    END IF;
END $$;
SET LOCAL ROLE sentinel_owner;
CREATE FUNCTION operacional.purge_access_review_execution_configuration(identifier text)
RETURNS bigint LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE canonical text; removed bigint;
BEGIN
    IF identifier IS NULL OR identifier !~ '^[0-9a-f]{32}$'
    THEN RAISE EXCEPTION 'Identidade invalida.' USING ERRCODE='23514'; END IF;
    canonical=identifier::uuid::text;
    PERFORM pg_advisory_xact_lock(1179995906,52);
    PERFORM pg_advisory_xact_lock(hashtextextended('sentinel/access-review/config/' || identifier,0));
    IF EXISTS (SELECT 1 FROM operacional.access_review_jobs WHERE id IN (identifier,canonical))
       OR EXISTS (SELECT 1 FROM operacional.access_review_executions WHERE execution_id IN (identifier,canonical))
    THEN RAISE EXCEPTION 'Historico ainda vinculado.' USING ERRCODE='23503'; END IF;
    DELETE FROM operacional.access_review_execution_configuration WHERE execution_id=identifier;
    GET DIAGNOSTICS removed=ROW_COUNT;
    RETURN removed;
END $$;
REVOKE ALL ON FUNCTION operacional.purge_access_review_execution_configuration(text)
    FROM PUBLIC,sentinel_reader,sentinel_api;
GRANT EXECUTE ON FUNCTION operacional.purge_access_review_execution_configuration(text) TO sentinel_collector;
-- Collector keeps no direct UPDATE/DELETE privilege on immutable snapshots.
COMMIT;
