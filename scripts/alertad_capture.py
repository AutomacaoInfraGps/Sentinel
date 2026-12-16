"""Validação e carga de captura anonimizada somente em banco temporário da prévia."""
from datetime import datetime, timezone
import json
from pathlib import Path
import re

from scripts.export_alertad_capture import FORMAT


def date(value):
    result=datetime.fromisoformat(value.replace('Z','+00:00'))
    if result.tzinfo is None:
        raise ValueError('Captura com data sem fuso')
    return result.astimezone(timezone.utc)


def load_capture(path):
    source=Path(path)
    if source.stat().st_size > 100_000_000:
        raise ValueError('Captura acima de 100 MB')
    data=json.loads(source.read_text(encoding='utf-8-sig'))
    if data.get('format') != FORMAT or data.get('anonymized') is not True:
        raise ValueError('Esperada captura AlertAD anonimizada no formato v1')
    now=date(data['captured_at_utc'])
    start=date(data['window_start_utc'])
    if not 0 < (now-start).total_seconds() <= 168*3600:
        raise ValueError('Janela de captura inválida')
    accounts=data['accounts']
    if not isinstance(accounts,list) or not 1<=len(accounts)<=10000:
        raise ValueError('Escopo inválido')
    sids=set()
    for account in accounts:
        sid=account['sid']
        if not re.fullmatch(r'S-1-5-21-1000000000-2000000000-3000000000-\d+',sid) or sid in sids:
            raise ValueError('Identidade de captura inválida')
        sids.add(sid)
        if not re.fullmatch(r'conta\.\d{3,5}',account['name']) or type(account['enabled']) is not bool:
            raise ValueError('Nome/estado de conta inválido')
        if account['status'] not in {'ok','unavailable'}:
            raise ValueError('Estado de consulta inválido')
        date(account['checked_at_utc'])
        if account['status']=='ok':
            for key in ('never_expires','must_change','locked_out'):
                if type(account[key]) is not bool:
                    raise ValueError('Estado AD inválido')
            for key in ('expires_at_utc','password_last_set_utc','locked_at_utc'):
                if account.get(key) is not None:
                    date(account[key])
            if not account['never_expires'] and not account['must_change'] and not account.get('expires_at_utc'):
                raise ValueError('Validade ausente')
    for key in ('authentications','lockouts','alerts'):
        rows=data[key]
        if not isinstance(rows,list) or len(rows)>200000:
            raise ValueError('Registros acima do limite')
        for row in rows:
            if row['sid'] not in sids or not start<=date(row['at'])<=now:
                raise ValueError('Registro fora do escopo/janela')
            if key=='authentications':
                if row['event_id'] not in {4624,4625,4768,4771,4776} or row['outcome'] not in {'success','failure','negotiation'}:
                    raise ValueError('Autenticação inválida')
                if type(row['after_lockout']) is not bool:
                    raise ValueError('Estado de bloqueio inválido')
                for code in ('status','substatus'):
                    if row.get(code) is not None and not re.fullmatch(r'0x[0-9a-fA-F]{1,8}',row[code]):
                        raise ValueError('Código inválido')
                if not isinstance(row['signals'],list) or any(s not in {'rejeitada_por_bloqueio','origem_publica','multiplas_origens','tentativa_com_conta_bloqueada'} for s in row['signals']):
                    raise ValueError('Sinal inválido')
            elif key=='lockouts' and row['kind'] not in {'4740','4767','ad_locked','ad_unlocked','ad_unavailable','out_of_scope'}:
                raise ValueError('Histórico de bloqueio inválido')
            elif key=='alerts' and (row['kind'] not in {'preventive','critical','locked','unlocked','ad_unlocked','after_lockout','public_origin'}
                    or row['severity'] not in {'warning','critical','info'}
                    or type(row['failure_count']) is not int or row['failure_count']<0):
                raise ValueError('Alerta inválido')
    return data


def import_records(store, capture):
    """Destino obrigatoriamente dry_run; não recebe caminho de banco produtivo."""
    if store.database_mode!='dry_run':
        raise ValueError('Captura permitida somente no banco dry_run da prévia')
    names={a['sid']:a['name'] for a in capture['accounts']}
    now=date(capture['captured_at_utc'])
    with store._connection(immediate=True) as connection:
        for index,row in enumerate(capture['authentications']):
            at=date(row['at']).isoformat()
            connection.execute('INSERT INTO authentication_events VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                (f'capture-auth-{index}',row['sid'],row['event_id'],at,at,index+1,'Anonimizado',row['outcome'],
                 row.get('status'),row.get('substatus'),None,None,None,None,
                 int(row['after_lockout']),json.dumps(row['signals'])))
        for index,row in enumerate(capture['lockouts']):
            connection.execute('INSERT INTO lockout_history VALUES (?,?,?,?,?)',
                (f'capture-lock-{index}',row['sid'],date(row['at']).isoformat(),row['kind'],'Anonimizado'))
        for account in capture['accounts']:
            if account['status']=='ok':
                connection.execute('INSERT INTO account_lockouts VALUES (?,?,?,?,?,?,?,?,?)',
                    (account['sid'],int(account['locked_out']),account.get('locked_at_utc'),
                     date(account['checked_at_utc']).isoformat(),None,date(account['checked_at_utc']).isoformat(),
                     None,'Captura AD','capture'))
        for index,row in enumerate(capture['alerts']):
            store._add_account_alert(connection,key=f'capture-alert-{index}',sid=row['sid'],
                name=names[row['sid']],kind=row['kind'],severity=row['severity'],at=date(row['at']),
                source='Anonimizado',channels=(),failure_count=row['failure_count'],
                details='Registro da captura offline; não representa novo envio de mensagem.')
