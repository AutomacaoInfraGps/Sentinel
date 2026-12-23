\set ON_ERROR_STOP on
BEGIN;
SET LOCAL lock_timeout = '3s';
SET LOCAL statement_timeout = '30s';
DO $$
BEGIN
    IF current_database() !~ '^sentinel_alertad_v1_rehearsal_[0-9]{8}_[0-9]{6}_[0-9]{3}$'
       OR inet_server_port() IS DISTINCT FROM 5433
       OR replace(current_setting('data_directory'), chr(92), '/') <> 'E:/Sentinel/PostgreSQL/data'
    THEN RAISE EXCEPTION 'Modelo permitido somente no isolado Sentinel.';
    END IF;
END $$;
CREATE SCHEMA operacional AUTHORIZATION sentinel_owner;
SET LOCAL ROLE sentinel_owner;
REVOKE ALL ON SCHEMA operacional FROM PUBLIC;
GRANT USAGE ON SCHEMA operacional TO sentinel_collector;
CREATE TABLE operacional.alertad_v1_state (
    id smallint PRIMARY KEY CHECK (id=1),
    source_schema smallint NOT NULL CHECK (source_schema=7),
    occurrence_highwater bigint NOT NULL CHECK (occurrence_highwater>=0)
);
REVOKE ALL ON operacional.alertad_v1_state FROM PUBLIC, sentinel_reader, sentinel_api;
GRANT SELECT, INSERT ON operacional.alertad_v1_state TO sentinel_collector;
CREATE TABLE operacional.alertad_v1_events (
    source_order bigint NOT NULL UNIQUE,
    "event_key" text COLLATE "C" NOT NULL,
    "event_id" bigint NOT NULL,
    "event_record_id" bigint NOT NULL,
    "source_computer" text COLLATE "C" NOT NULL,
    "channel" text COLLATE "C" NOT NULL,
    "time_created_utc" text COLLATE "C" NOT NULL,
    "target_user_name" text COLLATE "C" NOT NULL,
    "member_sid" text COLLATE "C" NOT NULL,
    "attentions_json" text COLLATE "C" NOT NULL,
    "received_at_utc" text COLLATE "C" NOT NULL,
    "action" text COLLATE "C",
    "group_scope" text COLLATE "C",
    "member_name" text COLLATE "C",
    "target_domain_name" text COLLATE "C",
    "target_sid" text COLLATE "C",
    "subject_user_sid" text COLLATE "C",
    "subject_user_name" text COLLATE "C",
    "subject_domain_name" text COLLATE "C",
    "subject_logon_id" text COLLATE "C",
    "alert_message" text COLLATE "C",
    "snapshot_version" bigint NOT NULL DEFAULT 0,
    "directory_resolution_status" text COLLATE "C",
    "directory_account_name" text COLLATE "C",
    "directory_domain_name" text COLLATE "C",
    "directory_display_name" text COLLATE "C",
    "directory_object_type" text COLLATE "C",
    "directory_error_code" text COLLATE "C",
    "collection_source" text COLLATE "C",
    "collection_checkpoint" text COLLATE "C",
    "event_key_version" bigint NOT NULL DEFAULT 1,
    "time_created_raw" text COLLATE "C",
    "collection_generation" text COLLATE "C",
    "collection_sequence" bigint,
    PRIMARY KEY ("event_key")
);
REVOKE ALL ON operacional.alertad_v1_events FROM PUBLIC, sentinel_reader, sentinel_api;
GRANT SELECT, INSERT ON operacional.alertad_v1_events TO sentinel_collector;
CREATE TABLE operacional.alertad_v1_account_alerts (
    source_order bigint NOT NULL UNIQUE,
    "event_key" text COLLATE "C" NOT NULL,
    "kind" text COLLATE "C" NOT NULL,
    "severity" text COLLATE "C" NOT NULL,
    "failure_count" bigint NOT NULL,
    PRIMARY KEY ("event_key"),
    FOREIGN KEY ("event_key") REFERENCES operacional.alertad_v1_events("event_key")
);
REVOKE ALL ON operacional.alertad_v1_account_alerts FROM PUBLIC, sentinel_reader, sentinel_api;
GRANT SELECT, INSERT ON operacional.alertad_v1_account_alerts TO sentinel_collector;
CREATE TABLE operacional.alertad_v1_account_lockouts (
    source_order bigint NOT NULL UNIQUE,
    "account_sid" text COLLATE "C" NOT NULL,
    "locked_out" bigint NOT NULL,
    "locked_at_utc" text COLLATE "C",
    "state_at_utc" text COLLATE "C" NOT NULL,
    "next_check_at_utc" text COLLATE "C",
    "checked_at_utc" text COLLATE "C",
    "check_error" text COLLATE "C",
    "source_server" text COLLATE "C",
    "revision" text COLLATE "C" NOT NULL,
    PRIMARY KEY ("account_sid")
);
REVOKE ALL ON operacional.alertad_v1_account_lockouts FROM PUBLIC, sentinel_reader, sentinel_api;
GRANT SELECT, INSERT ON operacional.alertad_v1_account_lockouts TO sentinel_collector;
CREATE TABLE operacional.alertad_v1_authentication_events (
    source_order bigint NOT NULL UNIQUE,
    "event_key" text COLLATE "C" NOT NULL,
    "account_sid" text COLLATE "C" NOT NULL,
    "event_id" bigint NOT NULL,
    "occurred_at_utc" text COLLATE "C" NOT NULL,
    "received_at_utc" text COLLATE "C" NOT NULL,
    "event_record_id" bigint NOT NULL,
    "source_computer" text COLLATE "C" NOT NULL,
    "outcome" text COLLATE "C" NOT NULL,
    "status" text COLLATE "C",
    "substatus" text COLLATE "C",
    "ip_address" text COLLATE "C",
    "workstation" text COLLATE "C",
    "logon_type" text COLLATE "C",
    "authentication_package" text COLLATE "C",
    "after_lockout" bigint NOT NULL,
    "signals_json" text COLLATE "C" NOT NULL,
    PRIMARY KEY ("event_key")
);
REVOKE ALL ON operacional.alertad_v1_authentication_events FROM PUBLIC, sentinel_reader, sentinel_api;
GRANT SELECT, INSERT ON operacional.alertad_v1_authentication_events TO sentinel_collector;
CREATE TABLE operacional.alertad_v1_authentication_state (
    source_order bigint NOT NULL UNIQUE,
    "account_sid" text COLLATE "C" NOT NULL,
    "evaluated_at_utc" text COLLATE "C" NOT NULL,
    "level" bigint NOT NULL,
    PRIMARY KEY ("account_sid")
);
REVOKE ALL ON operacional.alertad_v1_authentication_state FROM PUBLIC, sentinel_reader, sentinel_api;
GRANT SELECT, INSERT ON operacional.alertad_v1_authentication_state TO sentinel_collector;
CREATE TABLE operacional.alertad_v1_collection_checkpoints (
    source_order bigint NOT NULL UNIQUE,
    "source" text COLLATE "C" NOT NULL,
    "value" text COLLATE "C" NOT NULL,
    "updated_at_utc" text COLLATE "C" NOT NULL,
    "generation" text COLLATE "C" NOT NULL DEFAULT 'legacy',
    "sequence" bigint NOT NULL DEFAULT 0,
    PRIMARY KEY ("source")
);
REVOKE ALL ON operacional.alertad_v1_collection_checkpoints FROM PUBLIC, sentinel_reader, sentinel_api;
GRANT SELECT, INSERT ON operacional.alertad_v1_collection_checkpoints TO sentinel_collector;
CREATE TABLE operacional.alertad_v1_deliveries (
    source_order bigint NOT NULL UNIQUE,
    "event_key" text COLLATE "C" NOT NULL,
    "channel" text COLLATE "C" NOT NULL,
    "status" text COLLATE "C" NOT NULL,
    "attempts" bigint NOT NULL DEFAULT 0,
    "last_error" text COLLATE "C",
    "updated_at_utc" text COLLATE "C" NOT NULL,
    "next_attempt_at_utc" text COLLATE "C",
    "failure_kind" text COLLATE "C",
    "claim_token" text COLLATE "C",
    PRIMARY KEY ("event_key","channel"),
    FOREIGN KEY ("event_key") REFERENCES operacional.alertad_v1_events("event_key"),
    CHECK (status IN ('pending','sent','failed'))
);
REVOKE ALL ON operacional.alertad_v1_deliveries FROM PUBLIC, sentinel_reader, sentinel_api;
GRANT SELECT, INSERT ON operacional.alertad_v1_deliveries TO sentinel_collector;
CREATE TABLE operacional.alertad_v1_event_identity_aliases (
    source_order bigint NOT NULL UNIQUE,
    "alias_key" text COLLATE "C" NOT NULL,
    "event_key" text COLLATE "C" NOT NULL,
    "key_version" bigint NOT NULL,
    PRIMARY KEY ("alias_key"),
    FOREIGN KEY ("event_key") REFERENCES operacional.alertad_v1_events("event_key"),
    CHECK (key_version IN (1,2))
);
REVOKE ALL ON operacional.alertad_v1_event_identity_aliases FROM PUBLIC, sentinel_reader, sentinel_api;
GRANT SELECT, INSERT ON operacional.alertad_v1_event_identity_aliases TO sentinel_collector;
CREATE TABLE operacional.alertad_v1_lockout_history (
    source_order bigint NOT NULL UNIQUE,
    "entry_key" text COLLATE "C" NOT NULL,
    "account_sid" text COLLATE "C" NOT NULL,
    "occurred_at_utc" text COLLATE "C" NOT NULL,
    "kind" text COLLATE "C" NOT NULL,
    "source_server" text COLLATE "C",
    PRIMARY KEY ("entry_key")
);
REVOKE ALL ON operacional.alertad_v1_lockout_history FROM PUBLIC, sentinel_reader, sentinel_api;
GRANT SELECT, INSERT ON operacional.alertad_v1_lockout_history TO sentinel_collector;
CREATE TABLE operacional.alertad_v1_monitored_accounts (
    source_order bigint NOT NULL UNIQUE,
    "account_sid" text COLLATE "C" NOT NULL,
    "account_name" text COLLATE "C" NOT NULL,
    "user_principal_name" text COLLATE "C",
    "enabled" bigint NOT NULL,
    PRIMARY KEY ("account_sid")
);
REVOKE ALL ON operacional.alertad_v1_monitored_accounts FROM PUBLIC, sentinel_reader, sentinel_api;
GRANT SELECT, INSERT ON operacional.alertad_v1_monitored_accounts TO sentinel_collector;
CREATE TABLE operacional.alertad_v1_operational_occurrences (
    source_order bigint NOT NULL UNIQUE,
    "occurrence_id" bigint NOT NULL,
    "category" text COLLATE "C" NOT NULL,
    "component" text COLLATE "C" NOT NULL,
    "reason_code" text COLLATE "C" NOT NULL,
    "fingerprint" text COLLATE "C" NOT NULL,
    "occurred_at_utc" text COLLATE "C" NOT NULL,
    "source" text COLLATE "C",
    "resolved_at_utc" text COLLATE "C",
    "created_at_utc" text COLLATE "C" NOT NULL,
    PRIMARY KEY ("occurrence_id"),
    UNIQUE (category,fingerprint)
);
REVOKE ALL ON operacional.alertad_v1_operational_occurrences FROM PUBLIC, sentinel_reader, sentinel_api;
GRANT SELECT, INSERT ON operacional.alertad_v1_operational_occurrences TO sentinel_collector;
CREATE TABLE operacional.alertad_v1_runtime_metadata (
    source_order bigint NOT NULL UNIQUE,
    "key" text COLLATE "C" NOT NULL,
    "value" text COLLATE "C" NOT NULL,
    PRIMARY KEY ("key")
);
REVOKE ALL ON operacional.alertad_v1_runtime_metadata FROM PUBLIC, sentinel_reader, sentinel_api;
GRANT SELECT, INSERT ON operacional.alertad_v1_runtime_metadata TO sentinel_collector;
COMMIT;
