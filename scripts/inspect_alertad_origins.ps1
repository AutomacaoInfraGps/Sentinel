<# Leitura SQLite local: dia -> DC registrador -> regional/origem -> evento/codigo.
Sem AD, DNS, WinRM, worker, Graph ou alteracoes no banco. Saida no terminal ou CSV local opcional.
Mapa opcional CSV: Origem,Regional (uma linha para cada IP ou nome de estacao conhecido).
#>
[CmdletBinding()]
param(
    [string]$AccountName='Fortinet',
    [string]$Database='C:\AlertAD-Test\data\coleta-smoke.db',
    [string]$PythonPath='C:\Automacao\services\alertad_v1\.venv\Scripts\python.exe',
    [string]$StartDate='2026-11-22',
    [string]$EndDate='2026-11-26',
    [string]$MapCsv='',
    [string]$CsvDirectory='',
    [switch]$AsJson
)
$ErrorActionPreference='Stop'
foreach ($item in @($Database,$PythonPath)) {
    if (-not (Test-Path -LiteralPath $item -PathType Leaf)) { throw 'Confira Database e PythonPath: arquivo ausente.' }
}
if ($MapCsv -and -not (Test-Path -LiteralPath $MapCsv -PathType Leaf)) { throw 'Mapa CSV nao encontrado.' }
$collector = @'
from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
import csv
import ipaddress
import json
import re
import sqlite3
import sys
import time

IDS = (4771, 4776, 4625)
ZONE = timezone(timedelta(hours=-3))
DIAGNOSTIC = {'phase':'arguments', 'schema':None, 'code':'unknown'}


def diagnosis(exc):
    known = {
        'database is locked':'database_locked',
        'database table is locked':'database_locked',
        'interrupted':'query_timeout',
        'unable to open database file':'database_open_failed',
        'disk I/O error':'disk_io_error',
        'database or disk is full':'disk_full',
        'database disk image is malformed':'database_corrupt',
        'not a database':'not_sqlite_database',
        'attempt to write a readonly database':'readonly_access_failed',
    }
    reason = known.get(str(exc),DIAGNOSTIC['code'])
    symbol = getattr(exc,'sqlite_errorname','unavailable')
    number = getattr(exc,'sqlite_errorcode','unavailable')
    return (f"Falha AlertAD: fase={DIAGNOSTIC['phase']}; codigo={reason}; "
            f"tipo={type(exc).__name__}; sqlite={symbol}; numero={number}; "
            f"esquema={DIAGNOSTIC['schema']}. Banco nao foi alterado.")


def normalized(value):
    value = str(value or '').strip()
    if value in ('', '-'):
        return ''
    try:
        address = ipaddress.ip_address(value)
        if isinstance(address, ipaddress.IPv6Address):
            address = address.ipv4_mapped or address
        return str(address)
    except ValueError:
        return value.rstrip('.').casefold()


def mapping(path):
    result = {}
    if not path or path == '-':
        return result
    with open(path, encoding='utf-8-sig', newline='') as stream:
        sample = stream.read(4096)
        stream.seek(0)
        dialect = csv.Sniffer().sniff(sample, delimiters=',;')
        reader = csv.DictReader(stream, dialect=dialect)
        if reader.fieldnames != ['Origem', 'Regional']:
            raise ValueError('CSV deve ter cabecalho Origem,Regional.')
        for row in reader:
            key, region = normalized(row['Origem']), (row['Regional'] or '').strip()
            if not key or not region:
                raise ValueError('CSV possui origem/regional vazia.')
            if key in result and result[key] != region:
                raise ValueError('CSV possui origem associada a regionais diferentes.')
            result[key] = region
    return result


def collect(database, account, start_date, end_date, map_csv=''):
    DIAGNOSTIC.update(phase='arguments',schema=None,code='invalid_arguments')
    first = datetime.strptime(start_date, '%Y-%m-%d').replace(tzinfo=ZONE)
    last = datetime.strptime(end_date, '%Y-%m-%d').replace(tzinfo=ZONE)
    if not 0 <= (last-first).days < 31:
        raise ValueError('Escolha de 1 a 31 dias, com datas em ordem.')
    end = last + timedelta(days=1)
    start_utc, end_utc = first.astimezone(timezone.utc).isoformat(), end.astimezone(timezone.utc).isoformat()
    database = str(database)
    if database.startswith(('\\\\', '//')):
        raise ValueError('Use somente banco em disco local.')
    DIAGNOSTIC.update(phase='mapping',code='invalid_mapping')
    lookup = mapping(map_csv)
    cells = defaultdict(Counter)
    details = defaultdict(Counter)
    codes = defaultdict(Counter)
    bounds = {}
    deadline = time.monotonic() + 180
    DIAGNOSTIC.update(phase='sqlite_open',code='sqlite_error')
    with closing(sqlite3.connect(Path(database).resolve().as_uri()+'?mode=ro', uri=True, timeout=10)) as c:
        c.row_factory = sqlite3.Row
        c.execute('PRAGMA query_only=ON')
        c.set_progress_handler(lambda: int(time.monotonic() > deadline), 10000)
        c.execute('BEGIN')
        DIAGNOSTIC['phase'] = 'sqlite_preflight'
        DIAGNOSTIC['schema'] = c.execute('PRAGMA user_version').fetchone()[0]
        expected = {
            'monitored_accounts':{'account_sid','account_name'},
            'authentication_events':{'source_computer','ip_address','workstation','event_id',
                'status','substatus','occurred_at_utc','account_sid','outcome'},
        }
        for table, fields in expected.items():
            columns = {row['name'] for row in c.execute('PRAGMA table_info('+table+')')}
            if not columns:
                DIAGNOSTIC['code'] = 'missing_table_'+table
                raise ValueError('Required table missing')
            missing = fields-columns
            if missing:
                DIAGNOSTIC['code'] = 'missing_columns_'+','.join(sorted(missing))
                raise ValueError('Required columns missing')
        DIAGNOSTIC.update(phase='account_lookup',code='account_missing_or_ambiguous')
        accounts = c.execute('SELECT account_sid FROM monitored_accounts WHERE account_name=? COLLATE NOCASE', (account,)).fetchall()
        if len(accounts) != 1:
            raise ValueError('Conta ausente ou ambigua.')
        DIAGNOSTIC.update(phase='grouped_query',code='sqlite_error')
        rows = c.execute('''SELECT source_computer, ip_address, workstation, event_id,
                status, substatus,
                date(substr(occurred_at_utc,1,19),'-3 hours') AS day,
                MIN(occurred_at_utc) AS first_at, MAX(occurred_at_utc) AS last_at,
                COUNT(*) AS total
            FROM authentication_events
            WHERE account_sid=? AND outcome='failure' AND event_id IN (4771,4776,4625)
              AND occurred_at_utc>=? AND occurred_at_utc<?
            GROUP BY source_computer,ip_address,workstation,event_id,status,substatus,day''',
            (accounts[0]['account_sid'],start_utc,end_utc))
        for row in rows:
            dc = normalized(row['source_computer']) or '[DC nao informado]'
            ip, host = normalized(row['ip_address']), normalized(row['workstation'])
            matches = {lookup[value] for value in (ip,host) if value in lookup}
            if len(matches) == 1:
                region = next(iter(matches))
            elif len(matches) > 1:
                region = '[CONFLITO no mapa entre IP e estacao]'
            else:
                region = 'IP: '+ip if ip else 'Estacao: '+host if host else '[Origem nao informada]'
            day, event_id, total = row['day'], row['event_id'], row['total']
            cells[(day,dc,region)][event_id] += total
            details[(day,dc,region,ip,host)][event_id] += total
            codes[(day,dc,region)][(event_id,normalized(row['status']),normalized(row['substatus']))] += total
            previous = bounds.get(day)
            bounds[day] = (min(previous[0],row['first_at']),max(previous[1],row['last_at'])) if previous else (row['first_at'],row['last_at'])
    DIAGNOSTIC.update(phase='report',code='report_error')
    def counts(counter):
        return {str(i): counter[i] for i in IDS} | {'total':sum(counter.values())}
    dc_totals, origin_totals, dc_regions = defaultdict(Counter), defaultdict(Counter), defaultdict(Counter)
    for (day,dc,region), counter in cells.items():
        dc_totals[dc].update(counter)
        origin_totals[region].update(counter)
        dc_regions[(dc,region)].update(counter)
    days = []
    for offset in range((end-first).days):
        day = (first+timedelta(days=offset)).date().isoformat()
        groups = []
        day_counter = Counter()
        for dc in sorted({key[1] for key in cells if key[0]==day}):
            regions, dc_counter = [], Counter()
            keys = [key for key in cells if key[:2]==(day,dc)]
            for key in sorted(keys,key=lambda key:(-sum(cells[key].values()),key[2])):
                counter = cells[key]
                dc_counter.update(counter)
                origins = [dict(ip=key2[3] or None,station=key2[4] or None,**counts(details[key2]))
                           for key2 in sorted(details) if key2[:3]==key]
                failures = [dict(event_id=code[0],status=code[1] or None,substatus=code[2] or None,total=value)
                            for code,value in sorted(codes[key].items())]
                regions.append(dict(origin=key[2],counts=counts(counter),addresses=origins,codes=failures))
            day_counter.update(dc_counter)
            groups.append(dict(dc=dc,counts=counts(dc_counter),origins=regions))
        days.append(dict(day=day,has_records=bool(groups),counts=counts(day_counter) if groups else None,
                         first_event_at_utc=bounds.get(day,(None,None))[0],
                         last_event_at_utc=bounds.get(day,(None,None))[1],dcs=groups))
    return dict(start_date=start_date,end_date_inclusive=end_date,timezone='Brasilia (UTC-03)',
                total_records=sum(sum(counter.values()) for counter in cells.values()),
                dc_totals=[dict(dc=dc,**counts(counter),origins=[dict(origin=region,**counts(values))
                    for (server,region),values in sorted(dc_regions.items(),key=lambda item:-sum(item[1].values()))
                    if server==dc]) for dc,counter in sorted(dc_totals.items())],
                origin_totals=[dict(origin=region,**counts(counter)) for region,counter in sorted(origin_totals.items(),key=lambda item:-sum(item[1].values()))],
                days=days)


def display(report):
    def clean(value):
        return re.sub(r'[\x00-\x1f\x7f]', '', str(value))
    def line(label, counts, indent=''):
        print(indent+clean(label)+' | '+ ' | '.join(f'{i}: {counts[str(i)]}' for i in IDS)+f" | Total: {counts['total']}")
    print(f"PERIODO: {report['start_date']} a {report['end_date_inclusive']} inclusive | Brasilia")
    print('Registros de falha; nao representam logins unicos. Sem correlacao automatica entre protocolos.')
    print('DC = source_computer que registrou o evento; IP/estacao = origem informada.')
    print('Sem mapa, nao ha identificacao automatica da regional nem equivalencia IP/estacao.')
    print('Dias sem linhas sao SEM REGISTROS NA BASE, nao comprovam ausencia de falhas.')
    print('\nTOTAIS POR DC NO PERIODO')
    for row in report['dc_totals']:
        line(row['dc'],row)
        for origin in row['origins']:
            line(origin['origin'],origin,'  ')
    print('\nTOTAIS POR REGIONAL/ORIGEM NO PERIODO')
    for row in report['origin_totals']:
        line(row['origin'],row)
    for day in report['days']:
        print('\nDIA: '+day['day'])
        if not day['has_records']:
            print('  SEM REGISTROS NA BASE PARA ESTA CONTA/EVENTOS')
            continue
        line('Total do dia',day['counts'],'  ')
        first = datetime.fromisoformat(day['first_event_at_utc']).astimezone(ZONE)
        last = datetime.fromisoformat(day['last_event_at_utc']).astimezone(ZONE)
        print(f'  Primeiro/ultimo evento observado: {first:%H:%M:%S} / {last:%H:%M:%S} (nao garante cobertura integral)')
        for dc in day['dcs']:
            line('DC registrador: '+dc['dc'],dc['counts'],'  ')
            for region in dc['origins']:
                line(region['origin'],region['counts'],'    ')
                for address in region['addresses']:
                    line(f"IP={address['ip'] or '-'}; Estacao={address['station'] or '-'}",address,'      ')
                for code in region['codes']:
                    print(f"      Evento={code['event_id']}; Status={clean(code['status'] or '-')}; Substatus={clean(code['substatus'] or '-')}; Registros={code['total']}")
    print(f"\nTOTAL DO PERIODO: {report['total_records']}")


def export_csv(report, destination):
    """Tabelas para Excel; UTF-8 BOM, delimitador ponto e virgula, sem macros."""
    target = Path(destination)
    target.mkdir(parents=True,exist_ok=False)
    def write(name, headers, rows):
        # Campos vindos de eventos/mapa sao texto, nunca formulas de planilha.
        def safe(value):
            if value is None:
                return ''
            if isinstance(value,str):
                value = re.sub(r'[\x00-\x1f\x7f]',' ',value)
                if value.lstrip().startswith(('=','+','-','@')):
                    return "'"+value
            return value
        with (target/name).open('x',encoding='utf-8-sig',newline='') as stream:
            writer = csv.writer(stream,delimiter=';')
            writer.writerow(headers)
            for row in rows:
                writer.writerow([safe(value) for value in row])
    def counts(row):
        return [row[str(i)] for i in IDS]+[row['total']]
    summary, daily, addresses, codes, coverage = [], [], [], [], []
    for dc in report['dc_totals']:
        for origin in dc['origins']:
            summary.append([dc['dc'],origin['origin']]+counts(origin))
    def local(value):
        return datetime.fromisoformat(value).astimezone(ZONE).strftime('%Y-%m-%d %H:%M:%S') if value else ''
    for day in report['days']:
        coverage.append([day['day'],'Com registros' if day['has_records'] else 'Sem registros na base',
                         local(day['first_event_at_utc']),local(day['last_event_at_utc']),
                         day['counts']['total'] if day['has_records'] else None])
        for dc in day['dcs']:
            for origin in dc['origins']:
                prefix = [day['day'],dc['dc'],origin['origin']]
                daily.append(prefix+counts(origin['counts']))
                for address in origin['addresses']:
                    addresses.append(prefix+[address['ip'],address['station']]+counts(address))
                for code in origin['codes']:
                    codes.append(prefix+[code['event_id'],code['status'],code['substatus'],code['total']])
    event_headers = ['4771 - Falha Kerberos','4776 - Falha NTLM','4625 - Falha de logon','Total de registros']
    base_headers = ['Dia - Brasilia','DC registrador','Regional ou origem']
    write('01_Resumo_DC_Origem.csv',['DC registrador','Regional ou origem']+event_headers,summary)
    write('02_Detalhamento_Diario.csv',base_headers+event_headers,daily)
    write('03_IPs_Estacoes.csv',base_headers+['IP de origem','Estacao informada']+event_headers,addresses)
    write('04_Codigos_Falha.csv',base_headers+['Evento','Status','Substatus','Registros'],codes)
    write('05_Cobertura.csv',['Dia - Brasilia','Disponibilidade','Primeiro evento - Brasilia',
          'Ultimo evento - Brasilia','Registros selecionados'],coverage)
    (target/'LEIA-ME.txt').write_text(
        f"AlertAD - conta consultada, falhas 4771/4776/4625\nPeriodo: {report['start_date']} a {report['end_date_inclusive']}, inclusive. Brasilia.\n"
        "Abrir CSVs no Excel; codificacao UTF-8 e separador ponto e virgula.\n"
        "No Excel, Ctrl+T transforma os dados em tabela com filtros.\n"
        "01: resumo do periodo por DC/origem. 02: mesma divisao por dia.\n"
        "03: IPs e estacoes por dia/DC/origem. 04: codigos por dia/DC/origem/evento.\n"
        "05: disponibilidade e primeiro/ultimo horario observado.\n"
        "Cada arquivo e uma visao dos mesmos dados. NAO somar arquivos entre si.\n"
        "DC registrador nao e necessariamente a origem da tentativa.\n"
        "Sem mapa, IP e estacao nao sao associados automaticamente a uma regional.\n"
        "Contagens sao registros de falha, nao logins unicos. Nao ha correlacao entre protocolos.\n"
        "Sem registros na base nao comprova ausencia de falhas; horarios nao garantem cobertura integral.\n"
        "Campos de texto potencialmente interpretados como formulas recebem apostrofo de protecao.\n"
        "Arquivos contem identificadores internos: compartilhar somente com os responsaveis.\n",
        encoding='utf-8-sig')


if __name__ == '__main__':
    try:
        result = collect(*sys.argv[1:6])
        if len(sys.argv)>7 and sys.argv[7] != '-':
            export_csv(result,sys.argv[7])
            print('Planilhas CSV geradas com sucesso na pasta informada.')
        elif sys.argv[6] == 'json':
            print(json.dumps(result,ensure_ascii=True))
        else:
            display(result)
    except (ValueError, OSError, sqlite3.Error, csv.Error) as exc:
        print(diagnosis(exc),file=sys.stderr)
        raise SystemExit(1)
'@
$outputMode='text'
if ($AsJson) { $outputMode='json' }
$mapArgument='-'
if ($MapCsv) { $mapArgument=$MapCsv }
$csvArgument='-'
if ($CsvDirectory) { $csvArgument=$CsvDirectory }
$collector | & $PythonPath -B - $Database $AccountName $StartDate $EndDate $mapArgument $outputMode $csvArgument
if ($LASTEXITCODE -ne 0) { throw 'Consulta interrompida. Nenhuma migracao ou alteracao de dados foi executada.' }
