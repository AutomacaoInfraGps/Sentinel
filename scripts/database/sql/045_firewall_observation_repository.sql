\set ON_ERROR_STOP on
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';
DO $$
BEGIN
    IF (current_database() <> 'sentinel' AND current_database() !~
        '^sentinel_firewall_observation_rehearsal_[0-9]{8}_[0-9]{6}_[0-9]{3}$')
       OR inet_server_port() IS DISTINCT FROM 5433
       OR replace(current_setting('data_directory'), chr(92), '/') <> 'E:/Sentinel/PostgreSQL/data'
    THEN
        RAISE EXCEPTION 'Instancia divergente. Migracao cancelada.';
    END IF;
END
$$;
SET LOCAL ROLE sentinel_owner;
CREATE TABLE operacional.firewall_observation_runtime (
    id smallint PRIMARY KEY CHECK (id=1),
    version smallint NOT NULL CHECK (version=1),
    revisao bigint NOT NULL DEFAULT 1 CHECK (revisao>0),
    relatorio jsonb NOT NULL CHECK (jsonb_typeof(relatorio) = 'object'
        AND relatorio ? 'firewalls_por_regional' AND jsonb_typeof(relatorio->'firewalls_por_regional') = 'object'),
    criado_em timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    atualizado_em timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP
);
REVOKE ALL ON operacional.firewall_observation_runtime FROM PUBLIC, sentinel_reader, sentinel_api;
GRANT SELECT, INSERT ON operacional.firewall_observation_runtime TO sentinel_collector;
GRANT UPDATE (relatorio,revisao,atualizado_em) ON operacional.firewall_observation_runtime TO sentinel_collector;
COMMIT;
