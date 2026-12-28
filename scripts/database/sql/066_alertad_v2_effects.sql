\set ON_ERROR_STOP on
BEGIN;
SET LOCAL lock_timeout='3s';
SET LOCAL statement_timeout='30s';
DO $$
BEGIN
    IF current_database() !~ '^sentinel_alertad_v2_effects_[0-9]{8}_[0-9]{6}_[0-9]{3}$'
       OR current_user<>'sentinel_admin' OR inet_server_port() IS DISTINCT FROM 5433
       OR replace(current_setting('data_directory'),chr(92),'/')<>'E:/Sentinel/PostgreSQL/data'
    THEN RAISE EXCEPTION 'Efeitos V2 permitidos somente na nova copia isolada Sentinel.'; END IF;
END $$;
SET LOCAL ROLE sentinel_owner;
GRANT UPDATE ON operacional.alertad_v2_source_control,operacional.alertad_v2_table_control,
    operacional.alertad_v2_capture_capture_checkpoints,operacional.alertad_v2_capture_work_items,
    operacional.alertad_v2_capture_queue_counters,
    operacional.alertad_v2_effects_metadata,operacional.alertad_v2_effects_accounts,
    operacional.alertad_v2_effects_window_counts,operacional.alertad_v2_effects_daily_counts,
    operacional.alertad_v2_effects_event_details,operacional.alertad_v2_effects_latest_activity TO sentinel_collector;
GRANT DELETE ON operacional.alertad_v2_effects_exceptions,operacional.alertad_v2_effects_window_entries TO sentinel_collector;
COMMIT;
