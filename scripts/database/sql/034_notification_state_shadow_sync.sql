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
ALTER TABLE operacional.fontes_estado_notificacoes ADD COLUMN arquivo_inicial_sha256 varchar(64);
ALTER TABLE operacional.fontes_estado_notificacoes ADD COLUMN digest_inicial varchar(64);
UPDATE operacional.fontes_estado_notificacoes
    SET arquivo_inicial_sha256=arquivo_origem_sha256,digest_inicial=digest_carga;
ALTER TABLE operacional.fontes_estado_notificacoes ALTER COLUMN arquivo_inicial_sha256 SET NOT NULL;
ALTER TABLE operacional.fontes_estado_notificacoes ALTER COLUMN digest_inicial SET NOT NULL;
ALTER TABLE operacional.fontes_estado_notificacoes ADD CHECK (arquivo_inicial_sha256 ~ '^[0-9a-f]{64}$');
ALTER TABLE operacional.fontes_estado_notificacoes ADD CHECK (digest_inicial ~ '^[0-9a-f]{64}$');
ALTER TABLE operacional.usuarios_estado_notificacoes ADD COLUMN presente_na_fonte boolean NOT NULL DEFAULT true;
ALTER TABLE operacional.marcas_estado_notificacoes ADD COLUMN presente_na_fonte boolean NOT NULL DEFAULT true;
-- The existing UNIQUE(fonte_id,usuario_origem,tipo,notificacao_id) is the stable identity.
ALTER TABLE operacional.marcas_estado_notificacoes DROP CONSTRAINT marcas_estado_notificacoes_pkey;
CREATE UNIQUE INDEX marcas_notificacoes_ordem_atual
    ON operacional.marcas_estado_notificacoes(fonte_id,usuario_origem,tipo,ordem) WHERE presente_na_fonte;
CREATE TABLE operacional.sincronizacoes_estado_notificacoes (
    fonte_id varchar(120) PRIMARY KEY REFERENCES operacional.fontes_estado_notificacoes(id) ON DELETE RESTRICT,
    lido_em timestamptz NOT NULL,
    conteudo_sha256 varchar(64) NOT NULL CHECK (conteudo_sha256 ~ '^[0-9a-f]{64}$'),
    origem_config_sha256 varchar(64) NOT NULL CHECK (origem_config_sha256 ~ '^[0-9a-f]{64}$'),
    sincronizado_em timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP
);
REVOKE ALL ON operacional.sincronizacoes_estado_notificacoes FROM PUBLIC, sentinel_reader, sentinel_api;
GRANT SELECT ON operacional.sincronizacoes_estado_notificacoes TO sentinel_notificacoes_reader;
GRANT SELECT, INSERT, UPDATE ON operacional.sincronizacoes_estado_notificacoes TO sentinel_collector;
GRANT UPDATE (arquivo_origem_sha256,digest_carga) ON operacional.fontes_estado_notificacoes TO sentinel_collector;
GRANT UPDATE ON operacional.usuarios_estado_notificacoes, operacional.marcas_estado_notificacoes TO sentinel_collector;
COMMIT;
