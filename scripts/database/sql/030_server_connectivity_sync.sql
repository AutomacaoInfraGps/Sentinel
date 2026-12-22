\set ON_ERROR_STOP on
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';
DO $$
BEGIN
    IF current_database() <> 'sentinel'
       OR inet_server_port() IS DISTINCT FROM 5433
       OR replace(current_setting('data_directory'), chr(92), '/') <> 'E:/Sentinel/PostgreSQL/data'
    THEN
        RAISE EXCEPTION 'Instancia divergente. Migracao cancelada.';
    END IF;
END
$$;
SET LOCAL ROLE sentinel_owner;

ALTER TABLE operacional.conectividade_servidores
    ADD COLUMN presente_na_captura boolean NOT NULL DEFAULT true,
    ADD COLUMN atualizado_em timestamptz CHECK (isfinite(atualizado_em));

-- Preserve retired bindings without allowing two current bindings for the same IP.
ALTER TABLE operacional.conectividade_servidores
    DROP CONSTRAINT conectividade_servidores_fonte_id_ip_key;
CREATE UNIQUE INDEX conectividade_servidores_ip_presente_uidx
    ON operacional.conectividade_servidores (fonte_id, ip) WHERE presente_na_captura;

CREATE TABLE operacional.sincronizacoes_conectividade_servidores (
    fonte_id varchar(120) PRIMARY KEY
        REFERENCES operacional.fontes_conectividade_servidores(id) ON DELETE RESTRICT,
    versao integer NOT NULL CHECK (versao = 1),
    capturado_em timestamptz NOT NULL CHECK (isfinite(capturado_em)),
    cadastro_sha256 varchar(64) NOT NULL CHECK (cadastro_sha256 ~ '^[0-9a-f]{64}$'),
    observacoes_origem_sha256 varchar(64) NOT NULL CHECK (observacoes_origem_sha256 ~ '^[0-9a-f]{64}$'),
    projecao_sha256 varchar(64) NOT NULL CHECK (projecao_sha256 ~ '^[0-9a-f]{64}$'),
    digest_carga varchar(64) NOT NULL CHECK (digest_carga ~ '^[0-9a-f]{64}$'),
    snapshot_atomico boolean NOT NULL DEFAULT false CHECK (NOT snapshot_atomico),
    quantidade_servidores integer NOT NULL CHECK (quantidade_servidores > 0),
    sincronizado_em timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP
);

REVOKE ALL ON operacional.sincronizacoes_conectividade_servidores
    FROM PUBLIC, sentinel_reader, sentinel_api, sentinel_collector;
GRANT SELECT ON operacional.sincronizacoes_conectividade_servidores
    TO sentinel_servidores_conectividade_reader;
GRANT SELECT, INSERT, UPDATE ON operacional.sincronizacoes_conectividade_servidores
    TO sentinel_collector;
GRANT UPDATE ON operacional.conectividade_servidores TO sentinel_collector;
COMMIT;
