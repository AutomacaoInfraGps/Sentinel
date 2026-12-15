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

ALTER TABLE operacional.vpns_fortimanager
    ADD COLUMN presente_na_captura boolean NOT NULL DEFAULT true,
    ADD COLUMN atualizado_em timestamptz CHECK (isfinite(atualizado_em));

CREATE TABLE operacional.sincronizacoes_vpns_fortimanager (
    fonte_id varchar(120) PRIMARY KEY
        REFERENCES operacional.fontes_vpns_fortimanager(id) ON DELETE RESTRICT,
    capturado_em timestamptz NOT NULL CHECK (isfinite(capturado_em)),
    coletado_em timestamptz NOT NULL CHECK (isfinite(coletado_em) AND coletado_em <= capturado_em),
    digest_carga varchar(64) NOT NULL CHECK (digest_carga ~ '^[0-9a-f]{64}$'),
    projecao_sha256 varchar(64) NOT NULL CHECK (projecao_sha256 ~ '^[0-9a-f]{64}$'),
    quantidade_vpns integer NOT NULL CHECK (quantidade_vpns > 0),
    sincronizado_em timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP
);
REVOKE ALL ON operacional.sincronizacoes_vpns_fortimanager
    FROM PUBLIC, sentinel_reader, sentinel_api, sentinel_collector;
GRANT SELECT ON operacional.sincronizacoes_vpns_fortimanager TO sentinel_vpns_fortimanager_reader;
GRANT SELECT, INSERT, UPDATE ON operacional.sincronizacoes_vpns_fortimanager TO sentinel_collector;
GRANT UPDATE ON operacional.vpns_fortimanager TO sentinel_collector;
COMMIT;
