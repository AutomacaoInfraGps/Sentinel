"""Exercise configuration readers with synthetic data only in the isolated database."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import json
from pathlib import Path
import sys
import tempfile
import threading
from unittest.mock import patch
from uuid import uuid4

ROOT=Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:sys.path.insert(0,str(ROOT))

from scripts.database import migrate_access_review_configuration as migration
from services import access_review_configuration_repository as repository
from services import access_review_configuration_storage as storage
from services.access_review_v1 import settings, storage as documents, notifications, sharepoint_publication
from services.access_review_v1.automation.src.access_review_configuration import load_configuration


def require(condition):
    if not condition:raise repository.ConfigurationStoreError('conflito')


def synthetic():
    web={'browser_channel':'msedge','verify_tls':False,'allow_http':True,
         'timeout_seconds':40,'viewport':{'width':1920,'height':1080}}
    return {'auditorias':{'areas':['windows','linux','admanager','firewalls'],'tentativas':2},
            'linux':dict(web,zabbix_url='https://zabbix.synthetic.invalid',grafana_url='https://grafana.synthetic.invalid'),
            'admanager':dict(web,admanager_url='http://admanager.synthetic.invalid',verify_tls=True),
            'firewalls':dict(web,fortimanager_url='https://manager.synthetic.invalid',
                             fortianalyzer_url='https://analyzer.synthetic.invalid',
                             fortimanager_adom='synthetic',fortianalyzer_adom='synthetic'),
            'notifications':{'sino_habilitado':True},'sharepoint':None}


def exercise(repo,root):
    root=Path(root)
    original=synthetic()
    migration.require_empty(repo)
    repo.initialize(original)
    # These files deliberately disagree with SQL. No real configuration or
    # credential file is read, copied or opened by this rehearsal.
    (root/'config').mkdir()
    for name in repository.SOURCES:
        (root/'config'/f'{name}.json').write_text('{"legacy_source":true}',encoding='utf-8')
    (root/'modelos').mkdir(); (root/'credentials').mkdir()
    for filename in settings.MODELS.values():(root/'modelos'/filename).write_bytes(b'synthetic-model-not-rendered')
    (root/'credentials/credentials.json').write_text('{}')
    identifier,recovery=uuid4(),uuid4()
    with patch.object(storage,'DATA_ROOT',root), patch.object(storage,'enabled',return_value=True), \
            patch.object(storage,'AccessReviewConfigurationRepository',return_value=repo), \
            patch.object(notifications,'DATA_ROOT',root):
        storage.prepare(root,identifier)
        home=documents.collection_home(root,str(identifier),None,0)
        require(settings.load_settings(home)['tentativas']==2)
        require(not settings.configuration_diagnostics(root,['linux'],configuration_root=home))
        for name in ('linux','admanager','firewalls'):
            require(load_configuration(home/'config'/f'{name}.json')==original[name])
        require(not (home/'config/sharepoint.json').exists())
        require(sharepoint_publication.configuration(root) is None)
        changed=deepcopy(original)
        changed['auditorias']['tentativas']=5
        changed['notifications']['sino_habilitado']=False
        changed['sharepoint']={'enabled':True,'site_url':'https://synthetic.sharepoint.com/sites/review/',
                               'folder_path':'Documents/Review'}
        storage.save(changed,expected_revision=1)
        require(settings.load_settings(root)['tentativas']==5)
        require(settings.load_settings(home)['tentativas']==2)
        require(storage.prepare(root,identifier).payload==original)
        require(documents.collection_home(root,str(identifier),None,0)==home)
        require(sharepoint_publication.configuration(root)['folder_path']=='Documents/Review')
        require(sharepoint_publication.configuration(home) is None)
        with patch.object(notifications,'_connect',side_effect=AssertionError('Disabled notifications must not read history')):
            require(notifications.load_access_review_notifications(authorized=True)==[])
        storage.prepare(root,recovery,source_identifier=identifier)
        require(settings.load_settings(root/'runtime/g'/recovery.hex/'l')['tentativas']==2)
        # Unavailability must not consume the deliberately stale JSON source.
        with patch.object(repo,'read',side_effect=repository.ConfigurationStoreError()):
            try:settings.load_settings(root)
            except settings.ConfigurationError:pass
            else:raise repository.ConfigurationStoreError('conflito')
        require(repo.execution(identifier).payload==original)
        require(repo.execution(recovery).payload==original)
    return {'leitores_settings_e_coletores_por_adaptador_conferidos':True,
            'sino_desabilitado_sem_leitura_do_historico':True,'sharepoint_ausente_e_destino_conferidos':True,
            'configuracao_por_execucao_persistida_conferida':True,'alteracao_do_cadastro_nao_muda_execucao_anterior':True,
            'retry_e_remontagem_preservam_configuracao_original':True,
            'origem_json_divergente_nao_utilizada':True,'falha_sql_sem_fallback_conferida':True,
            'modelos_sinteticos_nao_renderizados':True,'revisao_cadastro_final':2}


def committed_repository(database,*,pin_barrier=None):
    require(isinstance(database,str) and migration.DATABASE.fullmatch(database))
    def connect(*,read_only):
        from scripts.database.postgresql_backup import runtime_guard
        from services.operational_postgres_credentials import read_collector_password
        import psycopg
        runtime_guard()
        options={}
        if pin_barrier is not None:
            class PinCursor(psycopg.Cursor):
                def execute(self,query,params=None,**kwargs):
                    if isinstance(query,str) and query.startswith('INSERT INTO operacional.access_review_execution_configuration '):
                        # Both transactions have observed absence and read the
                        # source before either attempts its unique-key insert.
                        pin_barrier.wait(timeout=15)
                    return super().execute(query,params,**kwargs)
            options['cursor_factory']=PinCursor
        return psycopg.connect(host='127.0.0.1',port=5433,dbname=database,user='sentinel_collector',
            password=read_collector_password(),connect_timeout=5,autocommit=False,
            options='-c search_path=pg_catalog -c timezone=UTC',**options)
    def identity(cursor):
        cursor.execute('SELECT current_database(), current_user, inet_server_port()')
        require(cursor.fetchone()==(database,'sentinel_collector',5433))
    return repository.AccessReviewConfigurationRepository(connection_factory=connect,identity_validator=identity)


def other_tables(repo):
    ignored={'access_review_configuration_runtime','access_review_execution_configuration'}
    return [item for item in migration.fingerprint(repo)
            if not(item['schema']=='operacional' and item['table'] in ignored)]


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database',required=True)
    args=parser.parse_args(argv)
    stage='validacao_contexto'
    try:
        from scripts.database.postgresql_backup import runtime_guard
        runtime_guard()
        repo=committed_repository(args.database)
        migration.require_empty(repo)
        with repo.cursor() as cursor:
            cursor.execute('SELECT count(*) FROM operacional.access_review_execution_configuration')
            require(cursor.fetchone()==(0,))
        before=other_tables(repo)
        stage='consumidores_sql_isolado'
        with tempfile.TemporaryDirectory(prefix='.config-consumers-',dir=ROOT/'instance') as directory:
            require(Path(directory).resolve().is_relative_to((ROOT/'instance').resolve()))
            result=exercise(repo,Path(directory).resolve())
        identifier=uuid4(); barrier=threading.Barrier(2)
        def pin():
            return committed_repository(args.database,pin_barrier=barrier).execution(identifier,pin=True)
        with ThreadPoolExecutor(max_workers=2) as pool:
            left,right=list(pool.map(lambda _:pin(),range(2)))
        require(left==right and left.revision==2)
        with repo.cursor() as cursor:
            cursor.execute('SELECT count(*) FROM operacional.access_review_execution_configuration')
            require(cursor.fetchone()==(3,))
        require(other_tables(repo)==before)
        result.update(modo='ensaio_consumidores_configuracoes_revisao_acessos_sql_isolado',
            banco_isolado=args.database,disputa_de_primeiro_pin_entre_conexoes_conferida=True,
            snapshots_por_execucao=3,outras_tabelas_preservadas=True,tabelas_conferidas=len(before),
            dados_sinteticos_confirmados_somente_no_isolado=True,backend_producao_alterado=False,
            commit_dados_sinteticos_executado=True,
            configuracoes_operacionais_e_credenciais_das_ferramentas_producao_acessadas=False,
            credencial_sql_existente_utilizada=True,pad_real_executado=False,
            jobs_reais_executados=False,automate_acionado=False,ferramentas_consultadas=False,
            banco_isolado_mantido=True,nomes_enderecos_contas_caminhos_e_segredos_exportados=False)
        print(json.dumps(result,indent=2,ensure_ascii=True))
        return 0
    except Exception as error:
        print(json.dumps({'modo':'ensaio_consumidores_configuracoes_nao_confirmado','etapa':stage,
            'codigo':error.code if isinstance(error,repository.ConfigurationStoreError) else 'indisponivel',
            'backend_producao_alterado':False,'orientacao':'Preserve o banco isolado; nao repetir nem ativar automaticamente.'}))
        return 1


if __name__=='__main__':raise SystemExit(main())
