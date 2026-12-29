\set ON_ERROR_STOP on
BEGIN;
SET LOCAL lock_timeout='3s';
SET LOCAL statement_timeout='30s';
DO $$
BEGIN
    IF current_database() !~ '^sentinel_alertad_v2_publication_[0-9]{8}_[0-9]{6}_[0-9]{3}$'
       OR current_user<>'sentinel_admin' OR inet_server_port() IS DISTINCT FROM 5433
       OR replace(current_setting('data_directory'),chr(92),'/')<>'E:/Sentinel/PostgreSQL/data'
    THEN RAISE EXCEPTION 'Publicacao V2 permitida somente na nova copia isolada Sentinel.'; END IF;
END $$;
SET LOCAL ROLE sentinel_owner;
CREATE TABLE operacional.alertad_v2_publication_metadata (
    singleton bigint PRIMARY KEY CHECK(singleton=1),
    application_id bigint NOT NULL CHECK(application_id=1094996018),
    schema_version bigint NOT NULL CHECK(schema_version=1)
);
INSERT INTO operacional.alertad_v2_publication_metadata VALUES (1,1094996018,1);
CREATE TABLE operacional.alertad_v2_scope_versions (
    revision bigint PRIMARY KEY CHECK(revision>0),
    source_text text COLLATE "C" NOT NULL CHECK(octet_length(source_text)<=5000000 AND jsonb_typeof(source_text::jsonb)='object')
);
CREATE TABLE operacional.alertad_v2_scope_head (
    singleton bigint PRIMARY KEY CHECK(singleton=1),
    revision bigint NOT NULL REFERENCES operacional.alertad_v2_scope_versions(revision)
);
CREATE TABLE operacional.alertad_v2_scope_accounts (
    revision bigint NOT NULL REFERENCES operacional.alertad_v2_scope_versions(revision),
    source_order bigint NOT NULL CHECK(source_order BETWEEN 1 AND 10000),
    account_sid text COLLATE "C" NOT NULL,
    account_name text COLLATE "C" NOT NULL,
    PRIMARY KEY(revision,source_order),UNIQUE(revision,account_sid)
);
CREATE TABLE operacional.alertad_v2_component_health (
    component text COLLATE "C" PRIMARY KEY CHECK(component IN ('runtime','directory','publication')),
    revision bigint NOT NULL CHECK(revision>0),
    payload_text text COLLATE "C" NOT NULL CHECK(octet_length(payload_text)<=65536 AND jsonb_typeof(payload_text::jsonb)='object')
);
CREATE TABLE operacional.alertad_v2_panel_projection (
    singleton bigint PRIMARY KEY CHECK(singleton=1),
    revision bigint NOT NULL CHECK(revision>0),
    scope_revision bigint NOT NULL REFERENCES operacional.alertad_v2_scope_versions(revision),
    payload_text text COLLATE "C" NOT NULL CHECK(octet_length(payload_text)<=16777216 AND jsonb_typeof(payload_text::jsonb)='object')
);
REVOKE ALL ON operacional.alertad_v2_publication_metadata,operacional.alertad_v2_scope_versions,
    operacional.alertad_v2_scope_head,operacional.alertad_v2_scope_accounts,
    operacional.alertad_v2_component_health,operacional.alertad_v2_panel_projection
    FROM PUBLIC,sentinel_reader,sentinel_api;
GRANT SELECT ON operacional.alertad_v2_publication_metadata TO sentinel_collector;
GRANT SELECT,INSERT ON operacional.alertad_v2_scope_versions,operacional.alertad_v2_scope_accounts TO sentinel_collector;
GRANT SELECT,INSERT,UPDATE ON operacional.alertad_v2_scope_head,
    operacional.alertad_v2_component_health,operacional.alertad_v2_panel_projection TO sentinel_collector;
CREATE INDEX alertad_v2_notices_month ON operacional.alertad_v2_directory_notices(channel,kind,day);
COMMIT;
