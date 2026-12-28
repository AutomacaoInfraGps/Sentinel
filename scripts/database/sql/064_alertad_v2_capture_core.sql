\set ON_ERROR_STOP on
BEGIN;
SET LOCAL lock_timeout='3s';
SET LOCAL statement_timeout='30s';
DO $$
BEGIN
    IF current_database() !~ '^sentinel_alertad_v2_core_[0-9]{8}_[0-9]{6}_[0-9]{3}$'
       OR current_user<>'sentinel_admin' OR inet_server_port() IS DISTINCT FROM 5433
       OR replace(current_setting('data_directory'),chr(92),'/')<>'E:/Sentinel/PostgreSQL/data'
    THEN RAISE EXCEPTION 'Nucleo V2 permitido somente na copia isolada Sentinel.'; END IF;
END $$;
SET LOCAL ROLE sentinel_owner;
GRANT UPDATE ON operacional.alertad_v2_source_control,
    operacional.alertad_v2_table_control,
    operacional.alertad_v2_capture_capture_checkpoints,
    operacional.alertad_v2_capture_work_items,
    operacional.alertad_v2_capture_queue_counters TO sentinel_collector;
COMMIT;
