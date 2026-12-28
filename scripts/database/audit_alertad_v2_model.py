"""Metadata-only V2 preflight. No history scan, store constructor or worker."""
from datetime import datetime,timezone
import json
import ntpath
import os
from pathlib import Path
import shutil
import sys

ROOT=Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path: sys.path.insert(0,str(ROOT))
from scripts.database import alertad_v2_model as model
from scripts.database.audit_alertad_source import load_config,local_file
from scripts.database.audit_alertad_v1_deployment import split_command,option,canonical,local_bytes
from services.alertad_v2_schema import STORES


def configured(*,root=ROOT,environ=None):
    config,present=load_config(Path(root)/'environment.json')
    section=config.get('alertad_v2',{})
    model.require(present and type(section) is dict)
    env=os.environ if environ is None else environ
    flag=str(env.get('SENTINEL_ALERTAD_V2_ENABLED',section.get('enabled',False))).casefold()
    model.require(flag in {'true','1'})
    value=env.get('SENTINEL_ALERTAD_V2_STATE_DIR',section.get('state_dir'))
    model.require(type(value) is str and Path(value).is_absolute())
    return Path(value)


def command_summary(command,root,*,read=local_bytes):
    tokens=split_command(command)
    runners=[p for p in tokens if canonical(p) and ntpath.basename(p).casefold()=='run_hml.py']
    wrappers=[p for p in tokens if canonical(p) and ntpath.basename(p).casefold()=='run_hml_scheduled.ps1']
    profile='nao_identificado'
    same=False
    if len(runners)==1:
        try: same=read(runners[0]).replace(b'\r\n',b'\n')==(ROOT/'services/alertad_v2/scripts/run_hml.py').read_bytes().replace(b'\r\n',b'\n')
        except (OSError,ValueError): pass
        count=sum(word=='--profile' for word in tokens)
        value=(option(tokens,'--profile') or 'core') if count<=1 else None
        if value in {'core','integrated'}: profile=value
    elif len(wrappers)==1:
        try:
            same=(read(wrappers[0]).replace(b'\r\n',b'\n')==(ROOT/'services/alertad_v2/scripts/run_hml_scheduled.ps1').read_bytes().replace(b'\r\n',b'\n') and
                  read(ntpath.join(ntpath.dirname(wrappers[0]),'run_hml.py')).replace(b'\r\n',b'\n')==
                  (ROOT/'services/alertad_v2/scripts/run_hml.py').read_bytes().replace(b'\r\n',b'\n'))
        except (OSError,ValueError): pass
        if same: profile='integrated'
    declared=Path(r'C:\AlertAD-Test\v2-integrated') if profile=='integrated' else Path(r'C:\AlertAD-Test\v2-state')
    match=canonical(str(declared))==canonical(str(root)) if same and profile!='nao_identificado' else None
    return {'runner_ou_wrapper_reconhecido':bool(runners or wrappers),'codigo_entrada_confere':same,
            'perfil_declarado':profile,'root_declarado_confere_com_configuracao_web':match,
            'ambiente_e_modulos_carregados_nao_comprovados':True}


def audit(root,inventory=None):
    root=Path(root)
    model.require(root.is_absolute())
    databases={}
    for kind,spec in STORES.items():
        path=root/spec['filename']
        try:
            model.require(local_file(path))
            with model.source(path,kind,metadata_only=True,seconds=2) as db:
                details={'schema_confirmado':True,'versao':spec['version'],
                    'tabelas':len(spec['tables']),'colunas':sum(len(t['columns']) for t in spec['tables'].values()),
                    'bytes_arquivo':path.stat().st_size,'contagens_de_historico_executadas':False}
                if kind=='capture':
                    details['highwater_autoincrement']=model.highwater(db,kind)
                    counters=dict(db.execute('SELECT lane,pending FROM queue_counters'))
                    model.require(set(counters)=={'recent','recovery'} and all(type(v) is int and v>=0 for v in counters.values()))
                    details['pendencias_declaradas_pelo_produtor']=counters
                databases[kind]=details
        except Exception as error:
            safe={'identidade_banco_divergente','versao_nao_suportada','modo_journal_divergente','tabelas_divergentes',
                  'views_triggers_nao_previstos','sequencia_nao_prevista','indices_divergentes','ddl_tabela_divergente',
                  'colunas_divergentes','foreign_keys_divergentes'}
            code=error.code if isinstance(error,model.ModelError) and error.code in safe else 'schema_ou_leitura_nao_confirmados'
            databases[kind]={'schema_confirmado':False,'codigo':code}
    healthy=None
    try:
        model.require((root/'health.json').stat().st_size<=65536)
        body,present=load_config(root/'health.json')
        model.require(present)
        instant=datetime.fromisoformat(body['heartbeat_utc'])
        age=(datetime.now(timezone.utc)-instant).total_seconds()
        healthy={'heartbeat_recente':-5<=age<=90,'status_operacional_reconhecido':body.get('status') in
                 {'running','capturing','capturing_with_gaps','recovering'},
                 'recuperacao_habilitada':body.get('recovery_enabled') is True}
    except Exception: pass
    tasks,processes=[],[]
    if inventory is not None:
        model.require(type(inventory) is dict and type(inventory.get('tasks')) is list and type(inventory.get('processes')) is list)
        model.require(len(inventory['tasks'])<=100 and len(inventory['processes'])<=100)
        for item in inventory['tasks']:
            report={name:item.get(name) is True for name in ('enabled','running','account_matches_web')}
            report['acoes']=[command_summary(command,root) for command in item.get('actions',[])]
            tasks.append(report)
        processes=[command_summary(command,root) for command in inventory['processes']]
    destination=Path(r'E:\Sentinel\PostgreSQL')
    free_destination=shutil.disk_usage(destination).free if destination.is_dir() else None
    return {'modo':'conferencia_modelo_e_deployment_alertad_v2_somente_leitura',
        'auditoria_confirmada':all(v['schema_confirmado'] for v in databases.values()),
        'bancos':databases,'health_declarado':healthy,'tarefas_candidatas_v2':tasks,'processos_python_candidatos_v2':processes,
        'consulta_processos_confirmada':inventory is not None and inventory.get('process_query_ok') is True,
        'espaco_livre_volume_origem_bytes':shutil.disk_usage(root).free,
        'espaco_livre_volume_postgresql_bytes':free_destination,
        'captura_effects_directory_commands_sao_uma_fronteira':True,
        'snapshot_atomico_entre_bancos':False,'contagens_da_fila_nao_foram_recalculadas':True,
        'tabelas_de_payloads_historicos_lidas':False,'health_lido_sem_exportar_conteudo_integral':healthy is not None,
        'cofre_acessado':False,'worker_iniciado':False,'ad_consultado':False,'postgresql_acessado':False,
        'arquivos_logicos_modificados':False,'backend_alterado':False,
        'nomes_contas_comandos_caminhos_e_segredos_exportados':False}


def main():
    try:
        from scripts.database.postgresql_backup import runtime_guard
        runtime_guard()
        raw=b'' if sys.stdin.isatty() else sys.stdin.buffer.read(1024*1024+1)
        model.require(len(raw)<=1024*1024)
        inventory=json.loads(raw.decode('utf-8-sig')) if raw.strip() else None
        result=audit(configured(),inventory)
        print(json.dumps(result,indent=2))
        return 0 if result['auditoria_confirmada'] else 1
    except Exception:
        print(json.dumps({'modo':'conferencia_modelo_alertad_v2_nao_confirmada','backend_alterado':False,'dados_sensiveis_exportados':False}))
        return 1


if __name__=='__main__': raise SystemExit(main())
