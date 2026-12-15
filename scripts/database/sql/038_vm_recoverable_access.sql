\set ON_ERROR_STOP on
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '30s';
DO $$
BEGIN
    IF current_database() <> 'sentinel' OR inet_server_port() IS DISTINCT FROM 5433
       OR replace(current_setting('data_directory'), chr(92), '/') <> 'E:/Sentinel/PostgreSQL/data'
    THEN
        RAISE EXCEPTION 'Instancia divergente. Migracao cancelada.';
    END IF;
END
$$;
SET LOCAL ROLE sentinel_owner;
LOCK TABLE operacional.vm_runtime_cadastro, operacional.vm_runtime_declaracoes,
    operacional.vm_runtime_acesso, operacional.vm_runtime_ativacao IN ACCESS EXCLUSIVE MODE;
DO $$
BEGIN
    IF EXISTS(SELECT 1 FROM operacional.vm_runtime_cadastro)
       OR EXISTS(SELECT 1 FROM operacional.vm_runtime_declaracoes)
       OR EXISTS(SELECT 1 FROM operacional.vm_runtime_acesso)
       OR EXISTS(SELECT 1 FROM operacional.vm_runtime_ativacao)
    THEN
        RAISE EXCEPTION 'Destino preenchido. Conversao automatica proibida.';
    END IF;
END
$$;
ALTER TABLE operacional.vm_runtime_acesso DROP CONSTRAINT vm_runtime_acesso_mecanismo_check;
ALTER TABLE operacional.vm_runtime_acesso ADD CONSTRAINT vm_runtime_acesso_mecanismo_check
    CHECK (mecanismo='fernet-recoverable-v1');
COMMIT;
