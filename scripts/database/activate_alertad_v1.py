"""Guarded V1 cutover operations; resume/check never repeat the import."""
import argparse
from contextlib import closing
from datetime import datetime, timezone
import json
import ntpath
import os
from pathlib import Path
import re
import subprocess
import sys

ROOT=Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path: sys.path.insert(0,str(ROOT))
from scripts.database import alertad_v1_cutover as transport, rehearse_alertad_v1 as model
from scripts.database.audit_alertad_v1_deployment import split_command, option
from scripts.database.migrate_regional_access import assert_private_acl
from scripts.database.postgresql_backup import runtime_guard, load_manifest, assert_backup_directory
from services import alertad_v1_storage as storage
from services.alertad_v1_schema import COLUMNS
from services.alertad_v1_sql_worker import LOCK_EXISTS, LOCK_NAMESPACE, LOCK_RESOURCE
from services.alertad_v1.src.alertad.config import Settings
from services.alertad_v1.src.alertad.worker import WorkerInstanceLock, WorkerAlreadyRunningError

BACKUPS=Path(r'E:\Sentinel\PostgreSQL\backups')
TABLES=('state',*COLUMNS,'worker_fence','cutover')
FILES={'worker-plan.json','frozen.json','backup.json','runtime-started.json','native-proof.json'}


class ActivationError(RuntimeError):
    def __init__(self, code, *, uncertain=False):
        self.code,self.uncertain=code,uncertain
        super().__init__('Ativacao SQL do V1 nao confirmada.')


def require(value, code='conflito'):
    if not value: raise ActivationError(code)


def private_file(folder,name):
    folder=Path(folder)
    require(folder.parent==BACKUPS and re.fullmatch(r'alertad-v1-cutover-[0-9]{8}_[0-9]{6}_[0-9]{3}',folder.name))
    require(name in FILES)
    storage._guard(folder/name)
    require(folder.is_dir())
    assert_private_acl(folder,folder/name)
    return folder/name


def read_json(path,limit=model.MAX_BYTES+16384):
    require(model.local_file(Path(path)) and path.stat().st_size<=limit)
    with path.open('rb') as handle: raw=handle.read(limit+1)
    require(len(raw)<=limit)
    return json.loads(raw.decode('utf-8-sig'),object_pairs_hook=storage._unique)


def write_once(path,value):
    storage._guard(path)
    with path.open('xb') as handle:
        handle.write(json.dumps(value,ensure_ascii=True,allow_nan=False).encode())
        handle.flush(); os.fsync(handle.fileno())


def parse_action(execute,arguments):
    require(ntpath.basename(execute).casefold()=='powershell.exe','acao_divergente')
    tokens=split_command(arguments)
    lower=[word.casefold() for word in tokens]
    require(lower.count('-file')==1 and '-command' not in lower and '-encodedcommand' not in lower,'acao_divergente')
    position=lower.index('-file')
    index=0
    while index<position:
        word=lower[index]
        if word in {'-nologo','-noprofile','-noninteractive'}: index+=1; continue
        choices={'-executionpolicy':{'bypass','remotesigned','allsigned','restricted','unrestricted','default','undefined'},
                 '-windowstyle':{'hidden','normal','minimized','maximized'}}
        require(word in choices and index+1<position and lower[index+1] in choices[word],'prefixo_shell_divergente')
        index+=2
    require(position+1<len(tokens) and storage.origin(tokens[position+1])==
        storage.origin(ROOT/'services/alertad_v1/scripts/run_worker.ps1'),'acao_divergente')
    options=tokens[position+2:]
    values={'-database','-settings','-environmentfile','-sentinelenvironmentfile','-accountscope','-logfile'}
    switches={'-monitorpasswordexpiry','-enablepasswordexpirydelivery'}
    found={}
    index=0
    while index<len(options):
        key=options[index].casefold()
        require(key not in found and key in values|switches,'argumentos_divergentes')
        if key in switches:
            found[key]=True; index+=1
        else:
            require(index+1<len(options),'argumentos_divergentes')
            found[key]=options[index+1]; index+=2
    require('-database' in found and '-settings' in found,'argumentos_divergentes')
    for name in values-{'-logfile'}:
        if name in found: storage.origin(found[name])
    return found


def plan(folder):
    value=read_json(private_file(folder,'worker-plan.json'),65536)
    require(type(value) is dict and set(value)=={'version','task_name','task_path','principal_sid','execute','arguments','working_directory','logon_type','run_level'})
    require(type(value['version']) is int and value['version']==1)
    require(all(type(value[key]) is str for key in value if key!='version'))
    require(re.fullmatch(r'S-1-\d+(?:-\d+)+',value['principal_sid']) is not None)
    parsed=parse_action(value['execute'],value['arguments'])
    require(storage.origin(parsed['-database'])==storage.origin(model.configured_source()),'origem_divergente')
    return value,parsed


def assert_stopped(value):
    code=r'''
$ErrorActionPreference='Stop'
$p=[Console]::In.ReadToEnd()|ConvertFrom-Json
function Sid($a) { if ($a -match '^S-1-') {return $a}; return ([Security.Principal.NTAccount]::new($a).Translate([Security.Principal.SecurityIdentifier])).Value }
$w=Get-ScheduledTask -TaskName 'AutomacaoWebStartup' -ErrorAction Stop
$v=Get-ScheduledTask -TaskName $p.task_name -TaskPath $p.task_path -ErrorAction Stop
if ($w.Settings.Enabled -or $v.Settings.Enabled -or $w.State -eq 'Running' -or $v.State -eq 'Running') {exit 1}
$sid=[Security.Principal.WindowsIdentity]::GetCurrent().User.Value
if ((Sid $w.Principal.UserId) -ne $sid -or (Sid $v.Principal.UserId) -ne $sid -or $p.principal_sid -ne $sid) {exit 1}
if ([string]$v.Principal.LogonType -cne $p.logon_type -or [string]$v.Principal.RunLevel -cne $p.run_level) {exit 1}
$a=@($v.Actions)
if ($a.Count -ne 1 -or $a[0].Execute -cne $p.execute -or $a[0].Arguments -cne $p.arguments -or [string]$a[0].WorkingDirectory -cne $p.working_directory) {exit 1}
if (@(Get-NetTCPConnection -State Listen -LocalPort 5000 -ErrorAction SilentlyContinue).Count -ne 0) {exit 1}
'''
    result=subprocess.run(['powershell.exe','-NoProfile','-NonInteractive','-Command',code],
        input=json.dumps(value),text=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=25)
    require(result.returncode==0,'escritores_nao_pausados')


def connect(*,read_only=True,database='sentinel'):
    require(database=='sentinel' or re.fullmatch(r'sentinel_alertad_v1_selection_[0-9]{8}_[0-9]{6}_[0-9]{3}',database))
    import psycopg
    from services.operational_postgres_credentials import read_collector_password
    return psycopg.connect(host='127.0.0.1',port=5433,dbname=database,user='sentinel_collector',
        password=read_collector_password(),connect_timeout=5,autocommit=False,
        options='-c search_path=pg_catalog -c timezone=UTC -c lock_timeout=3s -c statement_timeout=15s'+
                (' -c default_transaction_read_only=on' if read_only else ''))


def identity(cursor,database='sentinel'):
    cursor.execute('SELECT current_database(),current_user,inet_server_port()')
    require(cursor.fetchone()==(database,'sentinel_collector',5433),'identidade_sql_divergente')


def schema(cursor):
    found=[]
    for table in TABLES:
        cursor.execute('SELECT to_regclass(%s)',('operacional.alertad_v1_'+table,))
        found.append(cursor.fetchone()[0] is not None)
    require(not any(found) or all(found),'schema_parcial')
    return 'presente' if all(found) else 'ausente'


def verify_native(database):
    require(type(database) is str and re.fullmatch(r'sentinel_alertad_v1_selection_[0-9]{8}_[0-9]{6}_[0-9]{3}',database))
    with closing(connect(database=database)) as db,db.cursor() as cursor:
        identity(cursor,database); require(schema(cursor)=='presente')
        cursor.execute('SELECT source_schema,occurrence_highwater,next_source_order FROM operacional.alertad_v1_state WHERE id=1')
        row=cursor.fetchone(); require(row is not None and row[:2]==(7,57) and row[2]>43)
        cursor.execute('SELECT count(*) FROM operacional.alertad_v1_events'); require(cursor.fetchone()==(1,))
        cursor.execute("SELECT count(*) FROM operacional.alertad_v1_deliveries WHERE status='sent'"); require(cursor.fetchone()==(1,))
        cursor.execute('SELECT epoch,owner_pid FROM operacional.alertad_v1_worker_fence WHERE id=1')
        row=cursor.fetchone(); require(row is not None and row[0]>=2 and row[1] is None)


def verify_backup(folder):
    proof=read_json(private_file(folder,'native-proof.json'),65536)
    require(proof.get('verified') is True and type(proof.get('database')) is str and
        re.fullmatch(r'sentinel_alertad_v1_selection_[0-9]{8}_[0-9]{6}_[0-9]{3}',proof['database']))
    receipt=read_json(private_file(folder,'backup.json'),65536)
    require(receipt.get('backup_confirmado') is True)
    name=receipt.get('arquivo')
    require(type(name) is str and re.fullmatch(r'sentinel-[0-9]{8}T[0-9]{12}Z.dump',name))
    assert_backup_directory()
    load_manifest(BACKUPS/'automatico'/name.replace('.dump','.json'))


def frozen(folder):
    value=read_json(private_file(folder,'frozen.json'))
    require(type(value) is dict and set(value)=={'version','source','bundle'} and type(value['version']) is int and value['version']==1)
    require(type(value['source']) is str and storage.origin(value['source'])==storage.origin(model.configured_source()),'origem_divergente')
    model.validate(value['bundle'])
    return value


def check_source(value):
    require(model.read_source(Path(value['source']))==value['bundle'],'origem_alterada')


def preflight(folder,reviewed_database):
    _,arguments=plan(folder)
    require(storage.selection() is None,'selecao_existente')
    Settings.load(arguments['-settings']).validate_for_worker()
    for name in ('-settings','-environmentfile','-sentinelenvironmentfile','-accountscope'):
        if name in arguments: require(model.local_file(Path(arguments[name])),'arquivo_operacional_divergente')
    import win32evtlog, dotenv, msal, requests, psycopg
    verify_native(reviewed_database)
    with closing(connect()) as db,db.cursor() as cursor:
        identity(cursor); require(schema(cursor)=='ausente','destino_ja_existe')
    current=model.read_source(Path(arguments['-database']))
    require([r[2] for r in current['tables']['runtime_metadata'] if r[1]=='database_mode']==['production'])
    write_once(private_file(folder,'native-proof.json'),{'verified':True,'database':reviewed_database})
    return {**model.summary(current),'modo':'preflight_ativacao_alertad_v1',
        'ensaio_nativo_retido_conferido':True,'destino_sql_ausente':True,'argumentos_tarefa_preservados':True,
        'backend_alterado':False,'workers_alterados':False}


def capture(folder):
    value,args=plan(folder); verify_backup(folder); assert_stopped(value)
    require(storage.selection() is None,'selecao_existente')
    source=Path(args['-database'])
    with WorkerInstanceLock(source):
        current=model.read_source(source)
        write_once(private_file(folder,'frozen.json'),{'version':1,'source':str(source),'bundle':current})
        require(frozen(folder)['bundle']==current)
    return {**model.summary(current),'modo':'copia_fresca_alertad_v1_para_corte','copia_integral_conferida':True,
        'claims_e_prazos_incertos_preservados':True,'sqlite_origem_modificado':False,'backend_alterado':False}


def apply_once(db,value,*,guard,source_check):
    """Exactly one commit attempt; a lost response must be resolved by SELECT."""
    attempted=False
    try:
        guard(); source_check()
        with db.cursor() as cursor:
            identity(cursor)
            transport.load(cursor,value['bundle'],value['source'])
            guard(); source_check()
        attempted=True
        db.commit()
    except Exception:
        try: db.rollback()
        except Exception: pass
        if attempted: raise ActivationError('commit_incerto',uncertain=True) from None
        raise
    finally:
        active_error=sys.exc_info()[0] is not None
        try: db.close()
        except Exception:
            if not active_error: raise ActivationError('fechamento_nao_confirmado',uncertain=attempted) from None


def apply(folder):
    value,args=plan(folder); verify_backup(folder); assert_stopped(value)
    require(storage.selection() is None,'selecao_existente')
    data=frozen(folder)
    with WorkerInstanceLock(Path(data['source'])):
        apply_once(connect(read_only=False),data,guard=lambda:assert_stopped(value),source_check=lambda:check_source(data))
    return {'modo':'carga_alertad_v1_sql_confirmada','commit_executado':True,
        'comparacao_integral_confirmada':True,'backend_selecionado':False,'sqlite_origem_modificado':False}


def install_flags(source):
    expected=((storage.REQUIRED_PATH,{'version':1}),
              (storage.CONFIG_PATH,{'backend':'postgresql','origin':storage.origin(source)}))
    for path,payload in expected:
        if os.path.lexists(path): require(storage._flag(path)==payload,'selecao_divergente')
        else: write_once(path,payload)
    require(storage.require_source(source)==storage.origin(source))


def selected(folder):
    value,args=plan(folder); verify_backup(folder); assert_stopped(value)
    data=frozen(folder)
    with WorkerInstanceLock(Path(data['source'])):
        check_source(data)
        with closing(connect()) as db,db.cursor() as cursor:
            identity(cursor); transport.checked(cursor,data['bundle'],data['source'])
        install_flags(data['source'])
        require(storage.store(data['source']).schema_version()==7)
    return {'modo':'selecao_alertad_v1_sql_confirmada','backend':'postgresql_exclusivo',
        'comparacao_integral_confirmada':True,'fallback_sqlite_permitido':False,'nova_carga_executada':False}


def receipt(cursor,data):
    cursor.execute('SELECT source_path,source_digest FROM operacional.alertad_v1_cutover WHERE id=1')
    require(cursor.fetchone()==(storage.origin(data['source']),transport.digest(data['bundle'])),'recibo_divergente')


def verify_runtime(folder,*,mark=False):
    plan(folder); verify_backup(folder); data=frozen(folder)
    require(storage.require_source(data['source'])==storage.origin(data['source']))
    with storage.store(data['source'])._connection() as connection:
        with connection.db.cursor() as cursor: receipt(cursor,data)
    if mark:
        marker=private_file(folder,'runtime-started.json')
        if marker.exists(): require(read_json(marker)=={'version':1})
        else: write_once(marker,{'version':1})
    return data


def health(folder):
    data=verify_runtime(folder)
    with storage.store(data['source'])._connection() as connection:
        with connection.db.cursor() as cursor:
            cursor.execute('SELECT epoch,owner_pid FROM operacional.alertad_v1_worker_fence WHERE id=1')
            epoch,pid=cursor.fetchone()
            cursor.execute(LOCK_EXISTS,(pid,LOCK_NAMESPACE,LOCK_RESOURCE))
            live=cursor.fetchone()==(True,) and type(pid) is int and pid>0
            cursor.execute("SELECT value FROM operacional.alertad_v1_runtime_metadata WHERE key='alertad:worker:collection:v1'")
            row=cursor.fetchone(); status=json.loads(row[0]) if row else {}
            stamp=datetime.fromisoformat(status['at']) if status else None
            recent=stamp is not None and stamp.utcoffset() is not None and 0<=(datetime.now(timezone.utc)-stamp).total_seconds()<=120
            confirmed=live and type(status.get('epoch')) is int and status['epoch']==epoch and status.get('ok') is True and recent
    storage.reader(data['source']).status()
    return {'modo':'conferencia_alertad_v1_sql_apos_ativacao','backend_selecionado':True,
        'worker_sql_exclusivo_confirmado':live,'leitura_eventlog_recente_confirmada':bool(confirmed),
        'leitor_web_sql_confirmado':True,'sqlite_origem_utilizado_como_backend':False,
        'ativacao_confirmada':bool(confirmed),'v2_alterado':False,'envio_de_teste_executado':False}


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('operation',choices=('preflight','capture','apply','select','mark-started','verify-runtime','health'))
    parser.add_argument('--directory',type=Path,required=True)
    parser.add_argument('--reviewed-database')
    args=parser.parse_args(argv)
    try:
        runtime_guard()
        if args.operation=='preflight': result=preflight(args.directory,args.reviewed_database)
        elif args.operation=='capture': result=capture(args.directory)
        elif args.operation=='apply': result=apply(args.directory)
        elif args.operation=='select': result=selected(args.directory)
        elif args.operation in ('mark-started','verify-runtime'):
            verify_runtime(args.directory,mark=args.operation=='mark-started')
            result={'selecao_e_recibo_confirmados':True,'nova_carga_executada':False}
        else: result=health(args.directory)
        print(json.dumps(result,indent=2)); return 0
    except Exception as error:
        print(json.dumps({'modo':'ativacao_alertad_v1_nao_confirmada','etapa':args.operation,
            'codigo':error.code if isinstance(error,(ActivationError,storage.CoreError)) else
                'worker_legado_ainda_ativo' if isinstance(error,WorkerAlreadyRunningError) else 'dados_ou_sql_nao_confirmados',
            'resultado_de_commit_incerto_possivel':getattr(error,'uncertain',False),
            'orientacao':'Preserve tarefas, fontes, backup e selecao. Retomar nunca repete carga.'}))
        return 1


if __name__=='__main__': raise SystemExit(main())
