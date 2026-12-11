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
CREATE TABLE operacional.vm_runtime_cadastro (
    id varchar(240) COLLATE "C" PRIMARY KEY CHECK (id=btrim(id) AND id<>''),
    ip inet NOT NULL UNIQUE CHECK (masklen(ip)=CASE family(ip) WHEN 4 THEN 32 ELSE 128 END),
    codigo_regional varchar(120) NOT NULL REFERENCES operacional.regionais(codigo) ON UPDATE CASCADE ON DELETE RESTRICT,
    cadastro jsonb NOT NULL CHECK (jsonb_typeof(cadastro)='object'
        AND cadastro ?& ARRAY['id','name','ip','regional']
        AND jsonb_typeof(cadastro->'id')='string' AND jsonb_typeof(cadastro->'name')='string'
        AND jsonb_typeof(cadastro->'ip')='string' AND jsonb_typeof(cadastro->'regional')='string'
        AND cadastro->>'id'=id AND cadastro->>'ip'=host(ip)
        AND cadastro - ARRAY['id','name','ip','regional','description','grupo','tipo'] = '{}'::jsonb),
    revisao bigint NOT NULL DEFAULT 1 CHECK (revisao>0),
    criado_em timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    atualizado_em timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE operacional.vm_runtime_declaracoes (
    vm_id varchar(240) COLLATE "C" PRIMARY KEY REFERENCES operacional.vm_runtime_cadastro(id) ON DELETE CASCADE,
    campos jsonb NOT NULL CHECK (jsonb_typeof(campos)='object'
        AND campos - ARRAY['status','last_check','ipAddresses','host_id','host_name','operatingSystem',
                          'processors','memory','uptime','details','coletado_em'] = '{}'::jsonb),
    origem varchar(40) NOT NULL CHECK (origem IN ('legado_json','operador','verificador_web_declarado','vm_manager_declarado')),
    ip_declarado inet NOT NULL CHECK (masklen(ip_declarado)=CASE family(ip_declarado) WHEN 4 THEN 32 ELSE 128 END),
    atualizado_em timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE operacional.vm_runtime_acesso (
    vm_id varchar(240) COLLATE "C" PRIMARY KEY REFERENCES operacional.vm_runtime_cadastro(id) ON DELETE CASCADE,
    mecanismo varchar(60) NOT NULL CHECK (mecanismo='windows-dpapi-current-user-v1'),
    credencial bytea NOT NULL CHECK (octet_length(credencial)>0),
    atualizado_em timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP
);
REVOKE ALL ON operacional.vm_runtime_cadastro, operacional.vm_runtime_declaracoes, operacional.vm_runtime_acesso
    FROM PUBLIC, sentinel_reader, sentinel_api;
GRANT SELECT, INSERT, DELETE ON operacional.vm_runtime_cadastro TO sentinel_collector;
GRANT UPDATE (ip,codigo_regional,cadastro,revisao,atualizado_em) ON operacional.vm_runtime_cadastro TO sentinel_collector;
GRANT SELECT, INSERT ON operacional.vm_runtime_declaracoes, operacional.vm_runtime_acesso TO sentinel_collector;
GRANT UPDATE (campos,origem,ip_declarado,atualizado_em) ON operacional.vm_runtime_declaracoes TO sentinel_collector;
GRANT UPDATE (mecanismo,credencial,atualizado_em) ON operacional.vm_runtime_acesso TO sentinel_collector;
COMMIT;
