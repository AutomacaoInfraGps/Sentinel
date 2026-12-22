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

CREATE ROLE sentinel_vpns_fortimanager_reader NOLOGIN;
SET LOCAL ROLE sentinel_owner;

CREATE TABLE operacional.fontes_vpns_fortimanager (
    id varchar(120) PRIMARY KEY CHECK (id = 'sentinel_vpns_fortimanager_proxy'),
    versao integer NOT NULL CHECK (versao = 1),
    dispositivo_namespace varchar(240) NOT NULL CHECK (
        dispositivo_namespace = btrim(dispositivo_namespace)
        AND left(dispositivo_namespace, 13) = 'fortimanager:'
        AND length(dispositivo_namespace) > 13),
    dispositivo_nome varchar(240) NOT NULL CHECK (dispositivo_nome = btrim(dispositivo_nome) AND dispositivo_nome <> ''),
    vdom varchar(120) NOT NULL CHECK (vdom = 'root'),
    capturado_em timestamptz NOT NULL CHECK (isfinite(capturado_em)),
    estado_operacional_sha256 varchar(64) NOT NULL CHECK (estado_operacional_sha256 ~ '^[0-9a-f]{64}$'),
    catalogo_regionais_sha256 varchar(64) NOT NULL CHECK (catalogo_regionais_sha256 ~ '^[0-9a-f]{64}$'),
    projecao_sha256 varchar(64) NOT NULL CHECK (projecao_sha256 ~ '^[0-9a-f]{64}$'),
    digest_carga varchar(64) NOT NULL CHECK (digest_carga ~ '^[0-9a-f]{64}$'),
    snapshot_atomico boolean NOT NULL DEFAULT false CHECK (NOT snapshot_atomico),
    quantidade_vpns integer NOT NULL CHECK (quantidade_vpns > 0),
    importado_em timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (id, dispositivo_namespace, dispositivo_nome, vdom)
);

CREATE TABLE operacional.vpns_fortimanager (
    fonte_id varchar(120) NOT NULL,
    dispositivo_namespace varchar(240) NOT NULL,
    dispositivo_nome varchar(240) NOT NULL,
    vdom varchar(120) NOT NULL CHECK (vdom = 'root'),
    tunel varchar(240) NOT NULL CHECK (tunel = btrim(tunel) AND tunel <> ''),
    codigo_regional varchar(120) REFERENCES operacional.regionais(codigo)
        ON UPDATE CASCADE ON DELETE RESTRICT,
    regional_origem varchar(120) CHECK (regional_origem = btrim(regional_origem) AND regional_origem <> ''),
    vinculo_regional varchar(20) NOT NULL CHECK (vinculo_regional IN ('vinculado', 'ausente', 'nao_encontrado')),
    interface varchar(240),
    status varchar(7) NOT NULL CHECK (status IN ('online', 'offline')),
    coletado_em timestamptz NOT NULL CHECK (isfinite(coletado_em)),
    hora_verificacao_legada varchar(8) CHECK (
        hora_verificacao_legada ~ '^([01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]$'),
    via_coleta varchar(40) NOT NULL CHECK (via_coleta = 'fortimanager_proxy'),
    vdom_origem varchar(40) NOT NULL CHECK (vdom_origem = 'consulta_fortimanager'),
    capturado_em timestamptz NOT NULL CHECK (isfinite(capturado_em) AND coletado_em <= capturado_em),
    importado_em timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (dispositivo_namespace, dispositivo_nome, vdom, tunel),
    FOREIGN KEY (fonte_id, dispositivo_namespace, dispositivo_nome, vdom)
        REFERENCES operacional.fontes_vpns_fortimanager(id, dispositivo_namespace, dispositivo_nome, vdom)
        ON DELETE RESTRICT,
    CHECK ((codigo_regional IS NOT NULL AND vinculo_regional = 'vinculado'
            AND regional_origem IS NOT NULL)
        OR (codigo_regional IS NULL AND vinculo_regional = 'ausente'
            AND (regional_origem IS NULL OR regional_origem = 'SEM_REGIONAL'))
        OR (codigo_regional IS NULL AND vinculo_regional = 'nao_encontrado'
            AND regional_origem IS NOT NULL AND regional_origem <> 'SEM_REGIONAL'))
);

CREATE INDEX vpns_fortimanager_regional_idx ON operacional.vpns_fortimanager(codigo_regional);
REVOKE ALL ON operacional.fontes_vpns_fortimanager, operacional.vpns_fortimanager
    FROM PUBLIC, sentinel_reader, sentinel_api, sentinel_collector;
GRANT USAGE ON SCHEMA operacional TO sentinel_vpns_fortimanager_reader;
GRANT SELECT ON operacional.fontes_vpns_fortimanager, operacional.vpns_fortimanager
    TO sentinel_vpns_fortimanager_reader;
GRANT SELECT, INSERT ON operacional.fontes_vpns_fortimanager, operacional.vpns_fortimanager
    TO sentinel_collector;
COMMIT;
