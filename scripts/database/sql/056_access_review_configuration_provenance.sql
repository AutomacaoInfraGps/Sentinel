\set ON_ERROR_STOP on
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';
DO $$
BEGIN
    IF (current_database() <> 'sentinel' AND current_database() !~
        '^sentinel_access_review_config_rehearsal_[0-9]{8}_[0-9]{6}_[0-9]{3}$')
       OR inet_server_port() IS DISTINCT FROM 5433
       OR replace(current_setting('data_directory'),chr(92),'/') <> 'E:/Sentinel/PostgreSQL/data'
       OR to_regclass('operacional.access_review_execution_configuration') IS NULL
    THEN RAISE EXCEPTION 'Instancia ou schema divergente. Migracao cancelada.';
    END IF;
END $$;
SET LOCAL ROLE sentinel_owner;
ALTER TABLE operacional.access_review_execution_configuration
    ADD COLUMN origem_tipo text NOT NULL DEFAULT 'sql',
    ALTER COLUMN origem_revisao DROP NOT NULL,
    ALTER COLUMN estado DROP NOT NULL,
    ADD CONSTRAINT access_review_configuration_provenance CHECK (
        (origem_tipo='sql' AND origem_revisao IS NOT NULL AND origem_revisao>0 AND estado IS NOT NULL)
        OR (origem_tipo='legacy_copy' AND origem_revisao IS NULL AND estado IS NOT NULL)
        OR (origem_tipo='legacy_missing' AND origem_revisao IS NULL AND estado IS NULL)
    );
-- Existing SQL snapshots retain their positive source revision. Historical
-- copies have no invented SQL revision; missing copies have no invented payload.
-- Keep collector SELECT/INSERT only. Retention is a separate transactional step.
COMMIT;
