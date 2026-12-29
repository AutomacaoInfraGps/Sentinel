\set ON_ERROR_STOP on
BEGIN;
SET LOCAL lock_timeout='3s';
SET LOCAL statement_timeout='30s';
DO $$
BEGIN
    IF current_database() !~ '^sentinel_alertad_v2_directory_[0-9]{8}_[0-9]{6}_[0-9]{3}$'
       OR current_user<>'sentinel_admin' OR inet_server_port() IS DISTINCT FROM 5433
       OR replace(current_setting('data_directory'),chr(92),'/')<>'E:/Sentinel/PostgreSQL/data'
    THEN RAISE EXCEPTION 'Diretorio V2 permitido somente na nova copia isolada Sentinel.'; END IF;
END $$;
SET LOCAL ROLE sentinel_owner;
-- Worker-side synthetic proof only. No new roles or memberships; no web admission grant.
GRANT UPDATE ON operacional.alertad_v2_table_control,
    operacional.alertad_v2_directory_scope,operacional.alertad_v2_directory_passwords,
    operacional.alertad_v2_directory_jobs,operacional.alertad_v2_directory_lockouts,
    operacional.alertad_v2_commands_commands TO sentinel_collector;
GRANT DELETE ON operacional.alertad_v2_commands_worker TO sentinel_collector;
COMMIT;
