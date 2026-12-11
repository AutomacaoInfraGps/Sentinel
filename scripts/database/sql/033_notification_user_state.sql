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
CREATE ROLE sentinel_notificacoes_reader NOLOGIN;
SET LOCAL ROLE sentinel_owner;
CREATE TABLE operacional.fontes_estado_notificacoes (
    id varchar(120) PRIMARY KEY CHECK (id = 'sentinel_estado_notificacoes_usuario'),
    arquivo_origem_sha256 varchar(64) NOT NULL CHECK (arquivo_origem_sha256 ~ '^[0-9a-f]{64}$'),
    digest_carga varchar(64) NOT NULL CHECK (digest_carga ~ '^[0-9a-f]{64}$'),
    importado_em timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE operacional.usuarios_estado_notificacoes (
    fonte_id varchar(120) NOT NULL REFERENCES operacional.fontes_estado_notificacoes(id) ON DELETE RESTRICT,
    usuario_origem text COLLATE "C" NOT NULL CHECK (btrim(usuario_origem) <> ''),
    vistos_presentes boolean NOT NULL,
    dispensados_presentes boolean NOT NULL,
    visualizacao_presente boolean NOT NULL,
    visualizado_em_textual text,
    limpeza_presente boolean NOT NULL,
    limpo_em_textual text,
    importado_em timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (fonte_id,usuario_origem),
    CHECK (visualizacao_presente OR visualizado_em_textual IS NULL),
    CHECK (limpeza_presente OR limpo_em_textual IS NULL)
);
CREATE TABLE operacional.marcas_estado_notificacoes (
    fonte_id varchar(120) NOT NULL,
    usuario_origem text COLLATE "C" NOT NULL,
    tipo varchar(16) NOT NULL CHECK (tipo IN ('vista','dispensada')),
    ordem integer NOT NULL CHECK (ordem BETWEEN 1 AND 2000),
    notificacao_id text COLLATE "C" NOT NULL CHECK (btrim(notificacao_id) <> ''),
    importado_em timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (fonte_id,usuario_origem,tipo,ordem),
    UNIQUE (fonte_id,usuario_origem,tipo,notificacao_id),
    FOREIGN KEY (fonte_id,usuario_origem)
        REFERENCES operacional.usuarios_estado_notificacoes(fonte_id,usuario_origem) ON DELETE RESTRICT
);
REVOKE ALL ON operacional.fontes_estado_notificacoes, operacional.usuarios_estado_notificacoes,
    operacional.marcas_estado_notificacoes FROM PUBLIC, sentinel_reader, sentinel_api;
GRANT USAGE ON SCHEMA operacional TO sentinel_notificacoes_reader;
GRANT SELECT ON operacional.fontes_estado_notificacoes, operacional.usuarios_estado_notificacoes,
    operacional.marcas_estado_notificacoes TO sentinel_notificacoes_reader;
GRANT SELECT, INSERT ON operacional.fontes_estado_notificacoes, operacional.usuarios_estado_notificacoes,
    operacional.marcas_estado_notificacoes TO sentinel_collector;
COMMIT;
