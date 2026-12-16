"""Exportador independente, stdlib, SQLite mode=ro. Recebe a consulta AD por stdin."""
from __future__ import annotations

import argparse
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
import sqlite3
import sys

FORMAT = 'alertad-offline-capture-v1'

REQUIRED_COLUMNS = {
    'authentication_events': {'account_sid','event_id','occurred_at_utc','outcome','status','substatus',
                              'after_lockout','signals_json','event_key'},
    'lockout_history': {'account_sid','occurred_at_utc','kind','entry_key'},
    'account_alerts': {'kind','severity','failure_count','event_key'},
    'events': {'member_sid','time_created_utc','event_key'},
}


class CaptureError(ValueError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code=code


def validate_connection(connection):
    version=connection.execute('PRAGMA user_version').fetchone()[0]
    if version not in {5,6,7}:
        raise CaptureError('schema_incompatible', f'Esquema encontrado: {version}; suportados para leitura: 5, 6 e 7. Nao migrar producao para executar esta coleta.')
    available={}
    for table,required in REQUIRED_COLUMNS.items():
        columns={row[1] for row in connection.execute(f'PRAGMA table_info({table})')}
        available[table]=required<=columns
        if version<7 and table!='events':
            continue
        if not columns:
            raise CaptureError('missing_table_'+table,'Tabela necessaria ausente: '+table)
        missing=sorted(required-columns)
        if missing:
            raise CaptureError('missing_columns_'+table,'Colunas ausentes em '+table+': '+', '.join(missing))
    return dict(version=version,available=available)


def check_database(database):
    source=Path(database).resolve(strict=True)
    with closing(sqlite3.connect(source.as_uri()+'?mode=ro',uri=True,timeout=10)) as connection:
        connection.execute('PRAGMA query_only=ON')
        return validate_connection(connection)


def export_capture(database, directory, *, hours=24, max_records=50000):
    if not 1 <= hours <= 168 or not 1 <= max_records <= 200000:
        raise ValueError('Limites inválidos')
    now = datetime.fromisoformat(directory['captured_at_utc'].replace('Z', '+00:00'))
    if now.tzinfo is None:
        raise ValueError('Data sem fuso')
    now = now.astimezone(timezone.utc)
    start = now-timedelta(hours=hours)
    source = Path(database).resolve(strict=True)
    # Nenhum import do Sentinel/worker; nunca cria ou migra banco de origem.
    with closing(sqlite3.connect(source.as_uri()+'?mode=ro', uri=True, timeout=10)) as connection:
        connection.row_factory = sqlite3.Row
        connection.execute('PRAGMA query_only=ON')
        connection.execute('BEGIN')  # Snapshot consistente inclusive com o worker ativo/WAL.
        schema=validate_connection(connection)
        available=schema['available']
        accounts, mapping = [], {}
        for index, item in enumerate(directory['accounts'], 1):
            alias = f'S-1-5-21-1000000000-2000000000-3000000000-{1100+index}'
            mapping[item['sid']] = alias
            # Allowlist: nomes, UPNs, DNs, servidores e mensagens livres nunca são exportados.
            account = {key: item.get(key) for key in ('enabled','status','expires_at_utc',
                'password_last_set_utc','never_expires','must_change','locked_out','locked_at_utc','checked_at_utc')}
            account.update(sid=alias, name=f'conta.{index:03d}')
            accounts.append(account)
        bounds=(start.isoformat(), now.isoformat(), max_records+1)
        auth=connection.execute('''SELECT account_sid,event_id,occurred_at_utc,outcome,status,substatus,
            after_lockout,signals_json FROM authentication_events
            WHERE occurred_at_utc>=? AND occurred_at_utc<=?
            ORDER BY occurred_at_utc DESC,event_key DESC LIMIT ?''',bounds).fetchall() if available['authentication_events'] else []
        history=connection.execute('''SELECT account_sid,occurred_at_utc,kind FROM lockout_history
            WHERE occurred_at_utc>=? AND occurred_at_utc<=?
            ORDER BY occurred_at_utc DESC,entry_key DESC LIMIT ?''',bounds).fetchall() if available['lockout_history'] else []
        alerts=connection.execute('''SELECT e.member_sid AS account_sid,e.time_created_utc,a.kind,a.severity,a.failure_count
            FROM account_alerts a JOIN events e USING(event_key)
            WHERE e.time_created_utc>=? AND e.time_created_utc<=?
            ORDER BY e.time_created_utc DESC,e.event_key DESC LIMIT ?''',bounds).fetchall() if available['account_alerts'] else []
        # Não exporta tokens, mensagens livres, metadados, fila Graph ou configurações.
        signals={'rejeitada_por_bloqueio','origem_publica','multiplas_origens','tentativa_com_conta_bloqueada'}
        authentications=[]
        for row in auth[:max_records]:
            if row['account_sid'] not in mapping:
                continue
            codes={key: row[key] if isinstance(row[key],str) and re.fullmatch(r'0x[0-9a-fA-F]{1,8}',row[key]) else None
                   for key in ('status','substatus')}
            authentications.append(dict(sid=mapping[row['account_sid']],event_id=row['event_id'],
                at=row['occurred_at_utc'],outcome=row['outcome'],after_lockout=bool(row['after_lockout']),
                signals=[value for value in json.loads(row['signals_json']) if value in signals],**codes))
        safe_alerts={'preventive','critical','locked','unlocked','ad_unlocked','after_lockout','public_origin'}
        lockouts=[dict(sid=mapping[row['account_sid']],at=row['occurred_at_utc'],kind=row['kind'])
                  for row in history[:max_records] if row['account_sid'] in mapping
                  and row['kind'] in {'4740','4767','ad_locked','ad_unlocked','ad_unavailable','out_of_scope'}]
        notices=[dict(sid=mapping[row['account_sid']],at=row['time_created_utc'],kind=row['kind'],
                      severity=row['severity'],failure_count=row['failure_count'])
                 for row in alerts[:max_records] if row['account_sid'] in mapping and row['kind'] in safe_alerts]
    return dict(format=FORMAT,anonymized=True,captured_at_utc=now.isoformat(),
        window_start_utc=start.isoformat(),accounts=accounts,authentications=authentications,
        lockouts=lockouts,alerts=notices,
        metadata=dict(ad_success=sum(a['status']=='ok' for a in accounts),
                      ad_unavailable=sum(a['status']!='ok' for a in accounts),
                      truncated=any(len(rows)>max_records for rows in (auth,history,alerts)),
                      source_schema=schema['version'],
                      unavailable_sections=[section for section,table in
                          [('authentications','authentication_events'),('lockouts','lockout_history'),('alerts','account_alerts')]
                          if not available[table]]))


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database',required=True)
    parser.add_argument('--output')
    parser.add_argument('--check',action='store_true',help='Valida leitura/esquema antes de consultar o AD')
    parser.add_argument('--hours',type=int,default=24)
    parser.add_argument('--max-records',type=int,default=50000)
    args=parser.parse_args()
    phase='sqlite_preflight'
    try:
        schema=check_database(args.database)
        if args.check:
            print(f'Pre-validacao SQLite OK: leitura disponivel, esquema {schema["version"]}.')
            if not all(schema['available'].values()):
                print('Captura parcial: historicos ausentes neste esquema serao marcados como indisponiveis. Validade e bloqueio atual serao consultados no AD.')
            return 0
        if not args.output:
            raise CaptureError('output_required','Informe --output para exportar.')
        phase='input_json'
        directory=json.loads(sys.stdin.buffer.read().decode('utf-8-sig'))
        phase='sqlite_export'
        result=export_capture(args.database,directory,hours=args.hours,max_records=args.max_records)
        phase='write_output'
        with Path(args.output).open('x',encoding='utf-8') as stream:
            json.dump(result,stream,ensure_ascii=False)
        print(f'Contas: {len(result["accounts"])}; consultas AD OK: {result["metadata"]["ad_success"]}; indisponiveis: {result["metadata"]["ad_unavailable"]}.')
        print(f'Autenticacoes: {len(result["authentications"])}; historico de bloqueios: {len(result["lockouts"])}; alertas: {len(result["alerts"])}.')
        if result['metadata']['truncated']:
            print('ATENCAO: limite atingido; o recorte nao contem todo o historico da janela.')
        if result['metadata']['unavailable_sections']:
            print('Secoes indisponiveis no banco de origem: '+', '.join(result['metadata']['unavailable_sections'])+'.')
        print('Captura concluida, sem alteracao no banco de origem e sem envio de mensagens.')
    except Exception as exc:
        # Somente mensagens fixas e códigos; nunca traceback, caminhos ou conteúdo corporativo.
        code=getattr(exc,'code',None) or ('source_missing' if isinstance(exc,FileNotFoundError)
             else 'access_denied' if isinstance(exc,PermissionError)
             else 'invalid_json' if isinstance(exc,json.JSONDecodeError)
             else 'sqlite_error' if isinstance(exc,sqlite3.Error) else 'invalid_data')
        sqlite_code=getattr(exc,'sqlite_errorname','not_applicable')
        print(f'Falha AlertAD: fase={phase}; codigo={code}; tipo={type(exc).__name__}; sqlite={sqlite_code}.')
        if isinstance(exc,CaptureError):
            print(str(exc))
        print('Nenhum dado interno ou credencial foi incluido no diagnostico.')
        return 1
    return 0


if __name__=='__main__':
    raise SystemExit(main())
