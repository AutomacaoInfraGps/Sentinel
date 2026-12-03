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

CREATE ROLE sentinel_servidores_conectividade_reader NOLOGIN;
SET LOCAL ROLE sentinel_owner;

CREATE TABLE operacional.fontes_conectividade_servidores (
    id varchar(120) PRIMARY KEY CHECK (id = 'sentinel_conectividade_servidores_icmp'),
    versao integer NOT NULL CHECK (versao = 1),
    capturado_em timestamptz NOT NULL CHECK (isfinite(capturado_em)),
    cadastro_sha256 varchar(64) NOT NULL CHECK (cadastro_sha256 ~ '^[0-9a-f]{64}$'),
    observacoes_origem_sha256 varchar(64) NOT NULL CHECK (observacoes_origem_sha256 ~ '^[0-9a-f]{64}$'),
    projecao_sha256 varchar(64) NOT NULL CHECK (projecao_sha256 ~ '^[0-9a-f]{64}$'),
    digest_carga varchar(64) NOT NULL CHECK (digest_carga ~ '^[0-9a-f]{64}$'),
    snapshot_atomico boolean NOT NULL DEFAULT false CHECK (NOT snapshot_atomico),
    quantidade_servidores integer NOT NULL CHECK (quantidade_servidores > 0),
    importado_em timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE operacional.conectividade_servidores (
    fonte_id varchar(120) NOT NULL REFERENCES operacional.fontes_conectividade_servidores(id)
        ON UPDATE CASCADE ON DELETE RESTRICT,
    codigo_regional varchar(120) NOT NULL,
    id_origem varchar(240) NOT NULL CHECK (id_origem = btrim(id_origem) AND id_origem <> ''),
    ip inet NOT NULL CHECK (masklen(ip) = CASE family(ip) WHEN 4 THEN 32 ELSE 128 END),
    capturado_em timestamptz NOT NULL CHECK (isfinite(capturado_em)),
    tentativa_em timestamptz NOT NULL CHECK (isfinite(tentativa_em)),
    confirmada boolean NOT NULL,
    status_ultimo_confirmado varchar(7) CHECK (status_ultimo_confirmado IN ('online', 'offline')),
    ultima_confirmacao_em timestamptz CHECK (isfinite(ultima_confirmacao_em)),
    duracao_ultima_verificacao_segundos double precision CHECK (
        duracao_ultima_verificacao_segundos >= 0
        AND duracao_ultima_verificacao_segundos < 'Infinity'::double precision),
    erro_coleta_codigo varchar(80) CHECK (erro_coleta_codigo IN (
        'erro_execucao_ping', 'resposta_ping_nao_reconhecida')),
    importado_em timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (fonte_id, codigo_regional, id_origem),
    UNIQUE (fonte_id, ip),
    FOREIGN KEY (codigo_regional, id_origem) REFERENCES operacional.servidores(codigo_regional, id_origem)
        ON UPDATE CASCADE ON DELETE RESTRICT,
    CHECK (tentativa_em <= capturado_em),
    CHECK (ultima_confirmacao_em <= tentativa_em),
    CHECK ((status_ultimo_confirmado IS NULL) = (ultima_confirmacao_em IS NULL)),
    CHECK (status_ultimo_confirmado IS NOT NULL OR duracao_ultima_verificacao_segundos IS NULL),
    CHECK (NOT confirmada OR (
        status_ultimo_confirmado IS NOT NULL AND ultima_confirmacao_em IS NOT NULL
        AND duracao_ultima_verificacao_segundos IS NOT NULL AND erro_coleta_codigo IS NULL))
);

REVOKE ALL ON operacional.fontes_conectividade_servidores, operacional.conectividade_servidores
    FROM PUBLIC, sentinel_reader, sentinel_api, sentinel_collector;
GRANT USAGE ON SCHEMA operacional TO sentinel_servidores_conectividade_reader;
GRANT SELECT ON operacional.fontes_conectividade_servidores, operacional.conectividade_servidores
    TO sentinel_servidores_conectividade_reader;
GRANT SELECT, INSERT ON operacional.fontes_conectividade_servidores, operacional.conectividade_servidores
    TO sentinel_collector;
COMMIT;
