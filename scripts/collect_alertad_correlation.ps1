<# Coleta de correlacao: somente SQLite local, sem AD, worker, configuracoes ou Graph. #>
[CmdletBinding()]
param(
    [ValidateRange(1,5)][int]$TopAccounts = 5,
    [string]$AccountName,
    [string]$Database = 'C:\AlertAD-Test\data\coleta-smoke.db',
    [string]$PythonPath = 'C:\Automacao\services\alertad_v1\.venv\Scripts\python.exe',
    [string]$OutputDirectory = 'C:\AlertAD-Test\coletas',
    [string]$From = '2026-11-25T14:50:03.237363+00:00',
    [string]$To = '2026-11-26T14:50:03.237363+00:00'
)
$ErrorActionPreference='Stop'
foreach ($item in @($Database,$PythonPath)) {
    if (-not (Test-Path -LiteralPath $item -PathType Leaf)) { throw 'Arquivo obrigatorio ausente; confira Database/PythonPath.' }
}
$collector = @'
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import hmac
import ipaddress
import json
from pathlib import Path
import re
import secrets
import sqlite3
import sys
import time
from uuid import uuid4
from zipfile import ZipFile, ZIP_DEFLATED


def instant(value):
    text=value.replace('Z','+00:00')
    text=re.sub(r'(\.\d{6})\d+(?=[+-])',r'\1',text)
    result=datetime.fromisoformat(text)
    if result.tzinfo is None:
        raise ValueError('timezone_required')
    return result.astimezone(timezone.utc)


def collect(database, top_accounts, destination, start_text, end_text, account_name=None):
    top_accounts=int(top_accounts)
    if not 1<=top_accounts<=5:
        raise ValueError('top_accounts_must_be_between_one_and_five')
    start,end=instant(start_text),instant(end_text)
    if not 0 < (end-start).total_seconds() <= 48*3600:
        raise ValueError('window_must_be_between_zero_and_48_hours')
    source=Path(database).resolve(strict=True)
    output=Path(destination).resolve()
    output.mkdir(parents=True,exist_ok=True)
    filename='AlertAD-correlacao-'+datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')+'-'+uuid4().hex[:8]+'.zip'
    target=output/filename
    partial=output/(filename+'.partial')
    salt=secrets.token_bytes(32)
    aliases={'host':{},'ip':{},'package':{}}
    missing={'source_host':0,'ip':0,'workstation':0,'logon_type':0,'authentication_package':0}

    def alias(kind,value):
        text=str(value or '').strip().casefold().rstrip('.')
        if text in {'','-','::','0.0.0.0'}:
            return None
        if kind=='ip':
            try:
                address=ipaddress.ip_address(text)
                address=getattr(address,'ipv4_mapped',None) or address
                if address.is_unspecified:
                    return None
                text=str(address)
            except ValueError:
                pass
        values=aliases[kind]
        if text not in values:
            values[text]=kind+'.'+str(len(values)+1).zfill(3)
        return values[text]

    created=False
    try:
        with closing(sqlite3.connect(source.as_uri()+'?mode=ro',uri=True,timeout=5)) as connection:
            connection.row_factory=sqlite3.Row
            connection.execute('PRAGMA query_only=ON')
            deadline=time.monotonic()+120
            connection.set_progress_handler(lambda: int(time.monotonic()>deadline),10000)
            connection.execute('BEGIN')
            version=connection.execute('PRAGMA user_version').fetchone()[0]
            if version!=7:
                raise ValueError('correlation_requires_schema7_use_the_hml_database')
            explicit=account_name not in (None,'-','')
            if explicit:
                matches=connection.execute('''SELECT m.account_sid,
                    (SELECT COUNT(*) FROM account_alerts a JOIN events e USING(event_key)
                     WHERE e.member_sid=m.account_sid AND e.time_created_utc>=? AND e.time_created_utc<=?) AS alert_count
                    FROM monitored_accounts m WHERE m.account_name=? COLLATE NOCASE''',
                    (start.isoformat(),end.isoformat(),account_name.strip())).fetchall()
                if len(matches)!=1:
                    raise ValueError('account_not_found_or_ambiguous_in_hml_database')
            else:
                matches=connection.execute('''WITH ranked AS (
                SELECT e.member_sid AS sid,COUNT(*) AS alert_count
                FROM account_alerts a JOIN events e USING(event_key)
                WHERE e.time_created_utc>=? AND e.time_created_utc<=?
                GROUP BY e.member_sid
            ) SELECT m.account_sid,COALESCE(r.alert_count,0) AS alert_count
                FROM monitored_accounts m LEFT JOIN ranked r ON r.sid=m.account_sid
                WHERE m.enabled=1 ORDER BY alert_count DESC,m.account_sid LIMIT ?''',
                (start.isoformat(),end.isoformat(),top_accounts)).fetchall()
            if not explicit and len(matches)!=top_accounts:
                raise ValueError('not_enough_enabled_accounts_in_hml_database')
            selected={row['account_sid']:'conta.'+str(index).zfill(3) for index,row in enumerate(matches,1)}
            ranking=[dict(account=selected[row['account_sid']],alerts=row['alert_count'],records=0) for row in matches]
            ranking_by_alias={row['account']:row for row in ranking}
            placeholders=','.join('?' for _ in selected)
            context=dict(lockouts=[],alerts=[],truncated=False)
            if explicit:
                params=(*selected,start.isoformat(),end.isoformat())
                lockouts=connection.execute('''SELECT account_sid,occurred_at_utc,kind,source_server
                    FROM lockout_history WHERE account_sid IN ('''+placeholders+''')
                    AND occurred_at_utc>=? AND occurred_at_utc<=?
                    ORDER BY occurred_at_utc,entry_key LIMIT 5001''',params).fetchall()
                alerts=connection.execute('''SELECT e.member_sid,e.time_created_utc,a.kind,a.severity,a.failure_count
                    FROM account_alerts a JOIN events e USING(event_key)
                    WHERE e.member_sid IN ('''+placeholders+''') AND e.time_created_utc>=? AND e.time_created_utc<=?
                    ORDER BY e.time_created_utc,e.event_key LIMIT 5001''',params).fetchall()
                context['truncated']=len(lockouts)>5000 or len(alerts)>5000
                context['lockouts']=[dict(account=selected[row['account_sid']],occurred_at_utc=row['occurred_at_utc'],
                    kind=row['kind'],source_host=alias('host',row['source_server'])) for row in lockouts[:5000]]
                context['alerts']=[dict(account=selected[row['member_sid']],occurred_at_utc=row['time_created_utc'],
                    kind=row['kind'],severity=row['severity'],failure_count=row['failure_count']) for row in alerts[:5000]]
            cursor=connection.execute('''SELECT account_sid,event_key,event_id,event_record_id,occurred_at_utc,
                received_at_utc,source_computer,outcome,status,substatus,ip_address,workstation,
                logon_type,authentication_package,after_lockout FROM authentication_events
                WHERE account_sid IN ('''+placeholders+''') AND occurred_at_utc>=? AND occurred_at_utc<=?
                ORDER BY occurred_at_utc,event_key''',(*selected,start.isoformat(),end.isoformat()))
            total=0
            counts={}
            with ZipFile(partial,'x',ZIP_DEFLATED) as archive:
                created=True
                with archive.open('events.jsonl','w') as stream:
                    while True:
                        rows=cursor.fetchmany(2000)
                        if not rows:
                            break
                        for row in rows:
                            total+=1
                            codes={field:row[field] if isinstance(row[field],str) and re.fullmatch(r'0x[0-9a-fA-F]{1,8}',row[field]) else None for field in ('status','substatus')}
                            host=alias('host',row['source_computer'])
                            ip=alias('ip',row['ip_address'])
                            station=alias('host',row['workstation'])
                            logon=str(row['logon_type'] or '')
                            logon=logon if re.fullmatch(r'\d{1,3}',logon) else None
                            package=str(row['authentication_package'] or '').strip()
                            package=package.upper() if package.casefold() in {'kerberos','ntlm','negotiate','microsoft_authentication_package_v1_0'} else alias('package',package)
                            account_alias=selected[row['account_sid']]
                            ranking_by_alias[account_alias]['records']+=1
                            record=dict(account=account_alias,
                                event_key=hmac.new(salt,str(row['event_key']).encode('utf-8'),hashlib.sha256).hexdigest(),
                                event_id=row['event_id'],event_record_id=row['event_record_id'],
                                occurred_at_utc=row['occurred_at_utc'],received_at_utc=row['received_at_utc'],
                                source_host=host,ip=ip,workstation=station,
                                outcome=row['outcome'],logon_type=logon,authentication_package=package,
                                after_lockout=bool(row['after_lockout']),**codes)
                            for field in missing:
                                missing[field]+=record[field] is None
                            key=str(row['event_id'])+':'+str(row['outcome'])
                            counts[key]=counts.get(key,0)+1
                            stream.write((json.dumps(record,ensure_ascii=True)+'\n').encode('utf-8'))
                        if time.monotonic()>deadline:
                            raise TimeoutError('read_timeout_120_seconds')
                metadata=dict(format='alertad-correlation-capture-v1',anonymized=True,source_schema=version,
                    captured_at_utc=datetime.now(timezone.utc).isoformat(),
                    window_start_utc=start.isoformat(),window_end_utc=end.isoformat(),
                    accounts=len(selected),accounts_with_alerts=sum(row['alerts']>0 for row in ranking),
                    selection='explicit_account_name' if explicit else 'highest_alert_count_in_window_enabled_accounts',ranking=ranking,
                    context=context,
                    records=total,counts=counts,truncated=False,missing_fields=missing,
                    notes=['Account, host, IP and unknown package values replaced by consistent aliases within this file.',
                           'No shared transaction identifier or raw Windows XML is stored in this database.',
                           'No record cap. Completeness is relative to records still retained in the selected database.',
                           'This collection does not modify event counting, detection or delivery rules.'])
                archive.writestr('metadata.json',json.dumps(metadata,ensure_ascii=True,indent=2))
        partial.rename(target)
        hasher=hashlib.sha256()
        with target.open('rb') as stream:
            for block in iter(lambda: stream.read(1024*1024),b''):
                hasher.update(block)
        digest=hasher.hexdigest()
        with Path(str(target)+'.sha256').open('x',encoding='ascii') as stream:
            stream.write(digest+'  '+target.name+'\n')
        return target,digest,metadata
    finally:
        if created and partial.is_file():
            partial.unlink()


def main():
    try:
        target,digest,metadata=collect(*sys.argv[1:])
        print('Contas selecionadas: '+str(metadata['accounts'])+'; criterio: '+metadata['selection']+'.')
        print('Ranking anonimizado: '+json.dumps(metadata['ranking']))
        if metadata['accounts_with_alerts']<metadata['accounts']:
            print('ATENCAO: algumas das contas selecionadas nao possuem alertas na janela; os totais zero estao indicados no ranking.')
        print('Registros exportados: '+str(metadata['records'])+'; sem limite de quantidade na janela selecionada.')
        print('Distribuicao por evento/resultado: '+json.dumps(metadata['counts'],sort_keys=True))
        print('Campos ausentes: '+json.dumps(metadata['missing_fields'],sort_keys=True))
        if metadata['selection']=='explicit_account_name':
            print('Contexto: '+str(len(metadata['context']['lockouts']))+' registros de bloqueio; '+str(len(metadata['context']['alerts']))+' alertas.')
            if metadata['context']['truncated']:
                print('ATENCAO: contexto limitado a 5000 itens por tipo; eventos de autenticacao continuam sem corte.')
        print('Arquivo: '+str(target))
        print('SHA256: '+digest)
        print('Somente leitura SQLite; sem AD, worker ou Graph. Nomes e origens substituidos por aliases.')
        if metadata['records']==0:
            print('ATENCAO: nenhum registro encontrado; confira conta, periodo e retencao da base.')
        return 0
    except Exception as exc:
        code=str(exc) if type(exc) is ValueError and re.fullmatch(r'[a-z0-9_]+',str(exc)) else type(exc).__name__
        print('Falha na coleta de correlacao; codigo='+code+'. Dados internos omitidos.')
        return 1


if __name__=='__main__':
    raise SystemExit(main())
'@
$selector = if ($AccountName) { $AccountName } else { '-' }
$collector | & $PythonPath -B - $Database $TopAccounts $OutputDirectory $From $To $selector
if ($LASTEXITCODE -ne 0) { throw 'Coleta interrompida. Confira o codigo informado; nenhum ZIP parcial deve ser utilizado.' }
