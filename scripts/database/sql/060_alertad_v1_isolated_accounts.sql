\set ON_ERROR_STOP on
BEGIN;
SET LOCAL lock_timeout='3s';
SET LOCAL statement_timeout='30s';
DO $$
BEGIN
    IF current_database() !~ '^sentinel_alertad_v1_(accounts|runtime)_[0-9]{8}_[0-9]{6}_[0-9]{3}$'
       OR inet_server_port() IS DISTINCT FROM 5433
       OR replace(current_setting('data_directory'),chr(92),'/') <> 'E:/Sentinel/PostgreSQL/data'
    THEN RAISE EXCEPTION 'Contas permitidas somente no novo isolado Sentinel.';
    END IF;
END $$;
SET LOCAL ROLE sentinel_owner;
GRANT UPDATE ON operacional.alertad_v1_monitored_accounts,
    operacional.alertad_v1_authentication_events,operacional.alertad_v1_authentication_state,
    operacional.alertad_v1_account_lockouts,operacional.alertad_v1_runtime_metadata TO sentinel_collector;
GRANT DELETE ON operacional.alertad_v1_runtime_metadata TO sentinel_collector;
CREATE INDEX alertad_v1_auth_account_time ON operacional.alertad_v1_authentication_events(account_sid,occurred_at_utc);
CREATE INDEX alertad_v1_lockout_due ON operacional.alertad_v1_account_lockouts(next_check_at_utc);
CREATE INDEX alertad_v1_lockout_history_time ON operacional.alertad_v1_lockout_history(account_sid,occurred_at_utc);
COMMIT;
