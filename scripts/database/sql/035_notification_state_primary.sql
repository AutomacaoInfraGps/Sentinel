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
CREATE TABLE operacional.estado_sino_migracao (
    id integer PRIMARY KEY CHECK (id=1),
    digest_inicial varchar(64) NOT NULL CHECK (digest_inicial ~ '^[0-9a-f]{64}$'),
    ativado_em timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE operacional.estado_sino_usuarios (
    usuario text COLLATE "C" PRIMARY KEY CHECK (length(btrim(usuario)) > 0),
    estado jsonb NOT NULL CHECK (jsonb_typeof(estado)='object'),
    atualizado_em timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP
);
REVOKE ALL ON operacional.estado_sino_migracao, operacional.estado_sino_usuarios
    FROM PUBLIC, sentinel_reader, sentinel_api, sentinel_notificacoes_reader;
GRANT SELECT, INSERT ON operacional.estado_sino_migracao TO sentinel_collector;
GRANT SELECT, INSERT ON operacional.estado_sino_usuarios TO sentinel_collector;
GRANT UPDATE (estado,atualizado_em) ON operacional.estado_sino_usuarios TO sentinel_collector;
COMMIT;
