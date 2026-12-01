<# Diagnostico local de leitura. Nao inicia worker, nao grava SQLite/checkpoints/configuracoes. #>
[CmdletBinding()]
param(
    [string]$ProjectRoot='C:\AlertAD-Test\app',
    [string]$Database='C:\AlertAD-Test\data\coleta-smoke.db',
    [string]$Settings='C:\AlertAD-Test\config\settings.hml.json',
    [string]$LogFile='C:\AlertAD-Test\logs\conta-servico-smoke.jsonl'
)
$ErrorActionPreference='Stop'
$python=Join-Path $ProjectRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python -PathType Leaf)) { throw 'Python da HML nao encontrado. Confira ProjectRoot.' }
$probe = @'
from collections import Counter
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys


class TracedApi:
    def __init__(self,api):
        self.api=api
        self.calls=Counter()
        self.failure=None
        self.errors=[]
        self.next_sizes=[]

    def __getattr__(self,name):
        member=getattr(self.api,name)
        if not callable(member) or not name.startswith('Evt'):
            return member
        def traced(*args,**kwargs):
            self.calls[name]+=1
            if name=='EvtNext' and len(args)>1:
                self.next_sizes.append(args[1])
            try:
                return member(*args,**kwargs)
            except Exception as exc:
                self.failure=(name,getattr(exc,'winerror',None) or (exc.args[0] if exc.args and isinstance(exc.args[0],int) else None))
                self.errors.append(dict(api=self.failure[0],windows_error=self.failure[1]))
                raise
        return traced


def diagnose(project_root,database,settings,log_file,api=None):
    sys.path.insert(0,str(Path(project_root)/'src'))
    from alertad.contracts import EventCheckpoint
    from alertad.event_source import PyWin32EventLogBackend,WindowsEventLogSource
    if api is None:
        import win32evtlog as api
    config=json.loads(Path(settings).read_text(encoding='utf-8-sig'))
    batch=config.get('event_batch_size',500)
    if isinstance(batch,bool) or not isinstance(batch,int) or not 1<=batch<=500:
        raise ValueError('invalid_batch_size')
    channel=config.get('event_log_channel','ForwardedEvents')
    overlap=config.get('event_overlap_size',10)
    print('Configuracao: lote_logico='+str(batch)+'; overlap='+str(overlap))
    print('Runtime Python: '+sys.version.split()[0])
    path=Path(database).resolve()
    if str(path).startswith(('\\\\','//')):
        raise ValueError('database_must_be_local')
    with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True,timeout=5)) as c:
        c.execute('PRAGMA query_only=ON')
        row=c.execute('SELECT source,value,generation,sequence,updated_at_utc FROM collection_checkpoints WHERE source=?',
                      (channel.strip().casefold(),)).fetchone()
    checkpoint=EventCheckpoint(row[0],row[1],row[2],row[3]) if row else None
    print('Checkpoint existente: '+str(bool(row))+'; ultima_gravacao_utc='+str(row[4] if row else 'indisponivel'))
    log_path=Path(log_file)
    if log_path.is_file():
        with log_path.open(encoding='utf-8-sig',errors='replace') as stream:
            for line in stream:
                if 'windows_error=1734' not in line:
                    continue
                try:
                    timestamp=json.loads(line).get('timestamp_utc','indisponivel')
                except json.JSONDecodeError:
                    timestamp='indisponivel'
                print('Primeiro erro 1734 no arquivo atual, UTC: '+str(timestamp))
                break
    results=[]
    # Uma consulta independente por teste; todos partem do mesmo checkpoint em memoria.
    for limit in dict.fromkeys((batch,30,1)):
        trace=TracedApi(api)
        source=WindowsEventLogSource(channel,overlap_size=overlap,
            backend=PyWin32EventLogBackend(api=trace),include_lockouts=True,include_authentication=True)
        result=dict(logical_batch=limit)
        try:
            page=source.read_new_events(checkpoint,limit=limit)
            result.update(status='OK',events=len(page.events),has_more=page.has_more)
        except Exception as exc:
            result.update(status='ERROR',exception_type=type(exc).__name__,
                          reason=getattr(exc,'reason_code','unavailable'),
                          windows_error=getattr(exc,'windows_error',None))
        failed=result['status']=='ERROR' and trace.failure is not None
        result.update(failed_api=trace.failure[0] if failed else None,
                      native_error=trace.failure[1] if failed else None,
                      recovered_api_errors=trace.errors if result['status']=='OK' else [],
                      next_sizes=trace.next_sizes,calls=dict(trace.calls))
        results.append(result)
        print(json.dumps(result,ensure_ascii=True,sort_keys=True))
    print('Concluido: nenhuma configuracao, evento ou checkpoint foi gravado. Nenhum worker ou envio iniciado.')
    return results


if __name__=='__main__':
    try:
        diagnose(*sys.argv[1:5])
    except Exception as exc:
        print('Pre-diagnostico interrompido: tipo='+type(exc).__name__+
              '; sqlite='+str(getattr(exc,'sqlite_errorname','not_applicable'))+
              '. Confira caminhos/runtime e acesso de leitura. Nenhum dado foi alterado.',file=sys.stderr)
        raise SystemExit(1)
'@
$probe | & $python -B - $ProjectRoot $Database $Settings $LogFile
if ($LASTEXITCODE -ne 0) { throw 'Diagnostico interrompido; nenhuma alteracao aplicada.' }
