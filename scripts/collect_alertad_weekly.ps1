<# Tendencia historica de uma conta. Somente leitura SQLite local; sem WinRM, AD, worker ou Graph. #>
[CmdletBinding()]
param(
    [Parameter(Mandatory=$true)][string]$AccountName,
    [string]$Database='C:\AlertAD-Test\data\coleta-smoke.db',
    [string]$PythonPath='C:\Automacao\services\alertad_v1\.venv\Scripts\python.exe',
    [string]$OutputDirectory='C:\AlertAD-Test\coletas',
    [string]$StartDate='2026-11-22',
    [string]$EndDate='2026-11-28'
)
$ErrorActionPreference='Stop'
foreach ($item in @($Database,$PythonPath)) {
    if (-not (Test-Path -LiteralPath $item -PathType Leaf)) { throw 'Arquivo obrigatorio ausente; confira Database/PythonPath.' }
}
$collector = @'
from contextlib import closing
from datetime import datetime, timedelta, timezone
from collections import Counter, defaultdict
import csv
import hashlib
import io
import ipaddress
import json
from pathlib import Path
import re
import sqlite3
import sys
import time
from uuid import uuid4
from zipfile import ZipFile, ZIP_DEFLATED


def collect(database, account, destination, start_date, end_date):
    zone=timezone(timedelta(hours=-3))
    start=datetime.strptime(start_date,'%Y-%m-%d').replace(tzinfo=zone)
    last=datetime.strptime(end_date,'%Y-%m-%d').replace(tzinfo=zone)
    if not 0<=(last-start).days<14:
        raise ValueError('date_range_must_be_between_one_and_fourteen_days')
    end=last+timedelta(days=1)
    days=[(start+timedelta(days=i)).date().isoformat() for i in range((end-start).days)]
    start_utc,end_utc=start.astimezone(timezone.utc).isoformat(),end.astimezone(timezone.utc).isoformat()
    aliases={'host':{},'ip':{}}

    def alias(kind,value):
        text=str(value or '').strip().casefold().rstrip('.')
        if text in {'','-','::','0.0.0.0'}: return None
        if kind=='ip':
            try:
                address=ipaddress.ip_address(text)
                address=getattr(address,'ipv4_mapped',None) or address
                if address.is_unspecified: return None
                text=str(address)
            except ValueError: pass
        values=aliases[kind]
        if text not in values: values[text]=kind+'.'+str(len(values)+1).zfill(3)
        return values[text]

    source=Path(database).resolve(strict=True)
    with closing(sqlite3.connect(source.as_uri()+'?mode=ro',uri=True,timeout=5)) as c:
        c.row_factory=sqlite3.Row
        c.execute('PRAGMA query_only=ON')
        deadline=time.monotonic()+180
        c.set_progress_handler(lambda:int(time.monotonic()>deadline),10000)
        c.execute('BEGIN')
        version=c.execute('PRAGMA user_version').fetchone()[0]
        if version!=7: raise ValueError('weekly_requires_schema7_use_the_hml_database')
        accounts=c.execute('SELECT account_sid,enabled FROM monitored_accounts WHERE account_name=? COLLATE NOCASE',(account.strip(),)).fetchall()
        if len(accounts)!=1: raise ValueError('account_not_found_or_ambiguous_in_hml_database')
        sid=accounts[0]['account_sid']
        bounds=(sid,start_utc,end_utc)
        # A coluna e UTC. Remover a fracao antes do bucket evita arredondamento SQLite na virada do dia.
        global_days={r['day']:dict(records=r['total'],first_event_utc=r['first'],last_event_utc=r['last']) for r in c.execute('''
            SELECT date(substr(occurred_at_utc,1,19),'-3 hours') AS day,COUNT(*) AS total,
                MIN(occurred_at_utc) AS first,MAX(occurred_at_utc) AS last
            FROM authentication_events WHERE occurred_at_utc>=? AND occurred_at_utc<? GROUP BY day''',(start_utc,end_utc))}
        retained=c.execute('SELECT MIN(occurred_at_utc),MAX(occurred_at_utc),COUNT(*) FROM authentication_events WHERE account_sid=?',(sid,)).fetchone()
        groups=c.execute('''SELECT date(substr(occurred_at_utc,1,19),'-3 hours') AS day,event_id,outcome,
            status,substatus,COUNT(*) AS total,MIN(occurred_at_utc) AS first,MAX(occurred_at_utc) AS last
            FROM authentication_events WHERE account_sid=? AND occurred_at_utc>=? AND occurred_at_utc<?
            GROUP BY day,event_id,outcome,status,substatus ORDER BY day,event_id,outcome,status,substatus''',bounds).fetchall()
        minutes=[dict(r) for r in c.execute('''SELECT strftime('%Y-%m-%d %H:%M',substr(occurred_at_utc,1,19),'-3 hours') AS minute,
            event_id,outcome,COUNT(*) AS total FROM authentication_events
            WHERE account_sid=? AND occurred_at_utc>=? AND occurred_at_utc<?
            GROUP BY minute,event_id,outcome ORDER BY minute,event_id,outcome''',bounds)]
        # Origem agrupada no SQLite e substituida por aliases antes da exportacao.
        origins=Counter()
        for r in c.execute('''SELECT date(substr(occurred_at_utc,1,19),'-3 hours') AS day,event_id,outcome,
            source_computer,ip_address,workstation,COUNT(*) AS total FROM authentication_events
            WHERE account_sid=? AND occurred_at_utc>=? AND occurred_at_utc<?
            GROUP BY day,event_id,outcome,source_computer,ip_address,workstation''',bounds):
            origins[(r['day'],r['event_id'],r['outcome'],alias('host',r['source_computer']),
                     alias('ip',r['ip_address']),alias('host',r['workstation']))]+=r['total']
    failures_by_minute=Counter()
    for r in minutes:
        if r['outcome']=='failure':failures_by_minute[r['minute']]+=r['total']
    daily=[]
    details=[]
    for day in days:
        relevant=[r for r in groups if r['day']==day]
        total=sum(r['total'] for r in relevant)
        failures=sum(r['total'] for r in relevant if r['outcome']=='failure')
        event_counts=Counter()
        for r in relevant:
            status=r['status'] if isinstance(r['status'],str) and re.fullmatch(r'0x[0-9a-fA-F]{1,8}',r['status']) else None
            substatus=r['substatus'] if isinstance(r['substatus'],str) and re.fullmatch(r'0x[0-9a-fA-F]{1,8}',r['substatus']) else None
            details.append(dict(day=day,event_id=r['event_id'],outcome=r['outcome'],status=status,substatus=substatus,records=r['total']))
            if r['outcome']=='failure':event_counts[str(r['event_id'])]+=r['total']
        peaks=[(minute,count) for minute,count in failures_by_minute.items() if minute.startswith(day)]
        peak=max(peaks,key=lambda item:(item[1],item[0])) if peaks else None
        daily.append(dict(day=day,account='conta.001',observed_records=total,
            failure_records=failures if total else None,
            success_records=sum(r['total'] for r in relevant if r['outcome']=='success') if total else None,
            failure_by_event_id=dict(event_counts) if total else None,
            max_failure_records_one_event_id=max(event_counts.values(),default=0) if total else None,
            peak_failure_records_minute=peak[1] if peak else (0 if total else None),
            peak_minute=peak[0] if peak else None,
            first_account_event_utc=min((r['first'] for r in relevant),default=None),
            last_account_event_utc=max((r['last'] for r in relevant),default=None),
            account_coverage='has_retained_records' if total else 'no_retained_account_records',
            database_coverage='has_retained_records' if day in global_days else 'no_retained_database_records',
            database_observed_records=global_days.get(day,{}).get('records',0)))
    metadata=dict(format='alertad-weekly-trend-v1',captured_at_utc=datetime.now(timezone.utc).isoformat(),
        source_schema=version,account='conta.001',account_enabled_now=bool(accounts[0]['enabled']),
        anonymized=True,start_date_inclusive=start_date,end_date_inclusive=end_date,timezone='UTC-03:00',
        start_utc_inclusive=start_utc,end_utc_exclusive=end_utc,records=sum(d['observed_records'] for d in daily),
        truncated=False,account_retained_range=dict(first_event_utc=retained[0],last_event_utc=retained[1],records=retained[2]),
        daily=daily,details=details,database_retained_days=global_days,
        limitations=['Counts represent retained database records, not unique login attempts.',
                     'Missing days use null/N-D, not zero failures. Presence of records does not prove complete monitoring.',
                     'Scope history, worker uptime, source log retention and process name are not available in this capture.',
                     'Aliases are consistent across days only inside this export. No account names, SIDs or IPs are exported.',
                     'Aggregates only: does not export raw events or change detection, delivery or deduplication.'])
    assert sum(r['total'] for r in minutes)==metadata['records']
    assert sum(origins.values())==metadata['records']
    output=Path(destination).resolve();output.mkdir(parents=True,exist_ok=True)
    target=output/('AlertAD-semana-'+datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')+'-'+uuid4().hex[:8]+'.zip')
    partial=Path(str(target)+'.partial')
    def table(header,records):
        stream=io.StringIO(newline='');writer=csv.writer(stream);writer.writerow(header);writer.writerows(records)
        return ('\ufeff'+stream.getvalue()).encode('utf-8')
    created=False
    try:
        with ZipFile(partial,'x',ZIP_DEFLATED) as archive:
            created=True
            archive.writestr('metadata.json',json.dumps(metadata,ensure_ascii=True,indent=2))
            archive.writestr('daily.csv',table(['Data_Brasilia','Registros_observados','Falhas','Sucessos','Falhas_4625','Falhas_4771','Falhas_4776','Maior_total_por_tipo_nao_logins','Pico_falhas_minuto','Minuto_pico','Cobertura_conta','Cobertura_base'],
                ((d['day'],d['observed_records'],d['failure_records'],d['success_records'],
                  (d['failure_by_event_id'] or {}).get('4625',0) if d['observed_records'] else None,
                  (d['failure_by_event_id'] or {}).get('4771',0) if d['observed_records'] else None,
                  (d['failure_by_event_id'] or {}).get('4776',0) if d['observed_records'] else None,
                  d['max_failure_records_one_event_id'],d['peak_failure_records_minute'],d['peak_minute'],
                  d['account_coverage'],d['database_coverage']) for d in daily)))
            archive.writestr('minutes.csv',table(['Minuto_Brasilia','Evento','Resultado','Registros'],
                ((r['minute'],r['event_id'],r['outcome'],r['total']) for r in minutes)))
            archive.writestr('origins.csv',table(['Dia_Brasilia','Evento','Resultado','Emissor_alias','IP_alias','Estacao_alias','Registros'],
                ((*key,count) for key,count in sorted(origins.items(),key=lambda item:tuple(str(v or '') for v in item[0])))))
        partial.rename(target)
    finally:
        if created and partial.is_file():partial.unlink()
    hasher=hashlib.sha256()
    with target.open('rb') as stream:
        for block in iter(lambda:stream.read(1024*1024),b''):hasher.update(block)
    digest=hasher.hexdigest()
    with Path(str(target)+'.sha256').open('x',encoding='ascii') as stream:stream.write(digest+'  '+target.name+'\n')
    return target,digest,metadata


def main():
    try:
        target,digest,metadata=collect(*sys.argv[1:])
        print('Periodo Brasilia, inclusive: '+metadata['start_date_inclusive']+' a '+metadata['end_date_inclusive'])
        for d in metadata['daily']:
            print(d['day']+' | Falhas: '+(str(d['failure_records']) if d['failure_records'] is not None else 'N/D')+
                  ' | Registros da conta: '+str(d['observed_records'])+' | Base: '+d['database_coverage'])
        print('N/D significa ausencia de registros retidos, nao ausencia comprovada de falhas.')
        print('Arquivo: '+str(target));print('SHA256: '+digest)
        print('Somente leitura SQLite; sem WinRM, AD, worker ou Graph. Identificadores substituidos por aliases.')
        return 0
    except Exception as exc:
        code=str(exc) if type(exc) is ValueError and re.fullmatch(r'[a-z0-9_]+',str(exc)) else type(exc).__name__
        print('Falha na coleta semanal; codigo='+code+'. Dados internos omitidos.')
        return 1


if __name__=='__main__': raise SystemExit(main())
'@
$collector | & $PythonPath -B - $Database $AccountName $OutputDirectory $StartDate $EndDate
if ($LASTEXITCODE -ne 0) { throw 'Coleta semanal interrompida. Confira o codigo informado.' }
