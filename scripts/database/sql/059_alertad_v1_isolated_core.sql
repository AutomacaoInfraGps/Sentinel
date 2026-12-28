\set ON_ERROR_STOP on
BEGIN;
SET LOCAL lock_timeout='3s';
SET LOCAL statement_timeout='30s';
DO $$
BEGIN
    IF current_database() !~ '^sentinel_alertad_v1_(core|runtime)_[0-9]{8}_[0-9]{6}_[0-9]{3}$'
       OR inet_server_port() IS DISTINCT FROM 5433
       OR replace(current_setting('data_directory'), chr(92), '/') <> 'E:/Sentinel/PostgreSQL/data'
    THEN RAISE EXCEPTION 'Nucleo permitido somente no novo isolado Sentinel.';
    END IF;
END $$;
SET LOCAL ROLE sentinel_owner;
ALTER TABLE operacional.alertad_v1_state ADD COLUMN next_source_order bigint NOT NULL DEFAULT 1 CHECK (next_source_order>0);
GRANT UPDATE (next_source_order,occurrence_highwater) ON operacional.alertad_v1_state TO sentinel_collector;
GRANT UPDATE ON operacional.alertad_v1_events TO sentinel_collector;
GRANT UPDATE ON operacional.alertad_v1_collection_checkpoints TO sentinel_collector;
GRANT UPDATE ON operacional.alertad_v1_deliveries TO sentinel_collector;
GRANT UPDATE ON operacional.alertad_v1_operational_occurrences TO sentinel_collector;
CREATE INDEX alertad_v1_core_pending ON operacional.alertad_v1_deliveries(status,next_attempt_at_utc,updated_at_utc);
CREATE INDEX alertad_v1_core_alias_target ON operacional.alertad_v1_event_identity_aliases(event_key);
COMMIT;
