"""Read-only projection matching the approved monitor contract. No network client."""
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from urllib.parse import urlencode

from .directory_tasks import BRASILIA,EXPIRED_NOTICE_AFTER_DAYS,identity
from .readonly import read_database
from .runtime import read_health, write_health


TITLES={'critical':'Falhas críticas de acesso','preventive':'Aviso preventivo de acesso',
        'locked':'Bloqueio registrado','unlocked':'Desbloqueio registrado','after_lockout':'Tentativa de acesso após bloqueio',
        'password_expired':'Senha expirada','password_expiring':'Senha próxima do vencimento','ad_unlocked':'Desbloqueio confirmado por consulta ao AD'}


def password_view(state, now):
    base={'checked_at_utc':state.get('checked_at'),'last_success_at_utc':state.get('last_success') or (state.get('checked_at') if not state.get('error') else None),
          'expires_at_utc':state.get('expires_at'),'password_last_set_utc':state.get('last_set')}
    if not state:
        return dict(base,status='not_checked')
    base['stale']=not base['last_success_at_utc'] or datetime.fromisoformat(base['last_success_at_utc']).astimezone(BRASILIA).date()!=now.astimezone(BRASILIA).date()
    if state.get('error'):
        return dict(base,status='unavailable')
    if state.get('never_expires') or state.get('must_change'):
        return dict(base,status='never_expires' if state.get('never_expires') else 'must_change')
    expires=datetime.fromisoformat(state['expires_at'])
    delta=(expires.astimezone(BRASILIA).date()-now.astimezone(BRASILIA).date()).days
    return dict(base,status='expired' if now>=expires else 'valid',days_remaining=max(delta,0),expired_days=max(-delta,0))


def alert_view(row, names):
    kind=row['kind']
    severity='critical' if kind in {'critical','locked','after_lockout','password_expired'} else 'warning' if kind in {'preventive','password_expiring'} else 'info'
    name=names.get(row['account_id'],'Conta monitorada')
    message=TITLES.get(kind,'Aviso de conta')+'\nConta: '+name
    if kind in {'critical','preventive','after_lockout'}:
        message+='\nTentativas de login (1h): '+str(row['failure_count'])
    return {'notification_id':'alertad-v2:'+row['alert_id'],'title':TITLES.get(kind,'Aviso de conta'),
            'severity':severity,'occurred_at_utc':row['occurred_at'],'member_label':name,
            'account_sid':row['account_id'],'message':message,'group_name':'','event_id':None,
            'account_alert_kind':kind,'failed_events_last_hour':row['failure_count'],'persistent':False}


def expiry_notice_items(notice):
    """Keep account-level bell/history entries separate from transport grouping."""
    if notice['kind']=='password_expired_summary':
        payload=json.loads(notice['payload_json'])
        for account in payload.get('accounts',[]):
            days=account.get('expired_days')
            if type(days) is int and days>=EXPIRED_NOTICE_AFTER_DAYS and account.get('cycle'):
                yield dict(notice,notice_id=identity('expired',account['cycle'],notice['day'],'teams'),
                    kind='password_expired',account=account['account'],cycle=account['cycle'],days=days)
    elif notice['kind']=='password_expired' and notice['days'] is not None and notice['days']>=EXPIRED_NOTICE_AFTER_DAYS:
        yield notice


def build_projection(root, scope, *, now, source=None):
    root=Path(root)
    names=scope.accounts
    day=now.astimezone(BRASILIA).date().isoformat()
    local=now.astimezone(BRASILIA)
    months=[]
    for distance in range(5,-1,-1):
        index=local.year*12+local.month-1-distance
        months.append(f'{index//12:04d}-{index%12+1:02d}')
    try:
        health=source.health(now=now) if source is not None else read_health(root/'health.json',now=now)
    except (OSError,ValueError,KeyError):
        health={'status':'unavailable','stale':True}
    fresh=not health.get('stale') and health.get('status') in {'running','capturing','capturing_with_gaps','recovering'}
    directory={}
    if source is not None or (root/'directory.db').exists():
        with source.database('directory') if source is not None else read_database(root/'directory.db',0x41445432,(1,2)) as connection:
            passwords={row['account']:json.loads(row['state_json']) for row in connection.execute('SELECT * FROM passwords')}
            locks={row['account']:dict(row) for row in connection.execute('SELECT * FROM lockouts')}
            due={row['account']:row['due'] for row in connection.execute("SELECT account,MIN(due) AS due FROM jobs WHERE kind='lockout' AND status='pending' GROUP BY account")}
            raw_notices=[dict(row) for row in connection.execute("SELECT * FROM notices WHERE channel='teams' AND kind IN ('password_expired','password_expired_summary') ORDER BY rowid DESC LIMIT 100")]
            notices=[item for notice in raw_notices for item in expiry_notice_items(notice)]
            expiry_months=[]
            monthly_notices=[] if source is not None else [dict(row) for row in connection.execute("SELECT * FROM notices WHERE channel='teams' AND kind IN ('password_expired','password_expired_summary') AND day>=?",(months[0]+'-01',))]
            seen_expiry=set()
            for notice in monthly_notices:
                for item in expiry_notice_items(notice):
                    key=(item['account'],item['cycle'],item['day'])
                    if key not in seen_expiry:
                        expiry_months.append({'account':item['account'],'month':item['day'][:7],'total':1})
                        seen_expiry.add(key)
            if source is not None:
                expiry_months=source.expiry_months(months[0]+'-01')
    else:
        passwords,locks,due,notices,expiry_months={},{},{},[],[]
    accounts=[]
    monthly={month:dict(month=month,access=0,lockouts=0,expired=0) for month in months}
    ranking={sid:dict(account_sid=sid,account_name=name,access=0,lockouts=0,expired=0) for sid,name in names.items()}
    with source.database('effects') if source is not None else read_database(root/'effects.db',0x41444532,(2,)) as connection:
        states={row['account_id']:dict(row) for row in connection.execute('SELECT * FROM accounts')}
        counts={row['account_id']:dict(row) for row in connection.execute('SELECT * FROM daily_counts WHERE day=?',(day,))}
        activity={row['account_id']:dict(row) for row in connection.execute('SELECT * FROM latest_activity')}
        exempt={row[0] for row in connection.execute('SELECT name FROM exceptions')}
        for sid,name in names.items():
            state=states.get(sid,{})
            lock=locks.get(sid)
            locked,at=state.get('locked'),state.get('lock_at')
            if lock and lock.get('checked_at') and (at is None or lock['checked_at']>=at) and not lock.get('error'):
                locked,at=lock['locked'],lock['checked_at']
            today=counts.get(sid,{})
            failed=state.get('failures_hour',0)
            excluded=name.casefold() in exempt
            severity='critical' if locked or (failed>=3 and not excluded) else 'warning' if failed>=2 and not excluded else 'normal'
            last=activity.get(sid,{})
            accounts.append(dict(account_sid=sid,account_name=name,user_principal_name=None,locked_out=locked,
                lockout_state_at_utc=at,checked_at_utc=lock.get('checked_at') if lock else None,
                next_check_at_utc=due.get(sid),check_error=lock.get('error') if lock else None,
                failures_last_hour=failed,severity=severity,events_today=today.get('successes',0)+today.get('failures',0)+today.get('negotiations',0),
                success_events_today=today.get('successes',0),failure_events_today=today.get('failures',0),
                after_lockout_events_today=today.get('after_lockout',0),signals=[],last_authentication_at_utc=last.get('occurred_at'),
                last_origin=last.get('origin'),access_alerts_exempt=excluded,access_data_available=fresh,
                password_expiry=password_view(passwords.get(sid,{}),now),counting_method='maximum_per_event_id'))
        rows=connection.execute('SELECT * FROM alerts ORDER BY created_at DESC,alert_id DESC LIMIT 500').fetchall()
        alerts=[alert_view(row,names) for row in rows if row['account_id'] in names]
        start=datetime.fromisoformat(months[0]+'-01').replace(tzinfo=BRASILIA).astimezone(timezone.utc).isoformat()
        month_rows=source.alert_months(start) if source is not None else connection.execute('SELECT account_id,kind,occurred_at FROM alerts WHERE occurred_at>=?',(start,))
        for row in month_rows:
            if row['account_id'] not in names:
                continue
            month=row['month'] if source is not None else datetime.fromisoformat(row['occurred_at']).astimezone(BRASILIA).strftime('%Y-%m')
            if month in monthly and row['kind'] in {'critical','preventive','after_lockout','locked'}:
                key='lockouts' if row['kind']=='locked' else 'access'
                if key=='lockouts' or names[row['account_id']].casefold() not in exempt:
                    total=row['total'] if source is not None else 1
                    monthly[month][key]+=total
                    if month==months[-1]:
                        ranking[row['account_id']][key]+=total
    seen=set()
    for notice in notices:
        sid=notice['account']
        if sid not in names or notice['kind']=='password_expired_summary':
            continue
        key=(notice['cycle'],notice['kind'],notice['day'])
        if key in seen:
            continue
        seen.add(key)
        message=TITLES.get(notice['kind'],'Aviso de conta')+'\nConta: '+names[sid]
        if notice['days'] is not None:
            message+='\n'+('Expirada há ' if notice['kind']=='password_expired' else 'Expira em ')+str(notice['days'])+' dia(s).'
        active=notice['cycle']==passwords.get(sid,{}).get('cycle') and notice['kind'] in {'password_expired','password_expiring'}
        alerts.append(dict(notification_id='alertad-v2:'+notice['notice_id'],title=TITLES.get(notice['kind'],'Aviso de conta'),
            severity='critical' if notice['kind']=='password_expired' else 'warning' if notice['kind']=='password_expiring' else 'info',
            occurred_at_utc=json.loads(notice['payload_json']).get('created_at_utc'),
            member_label=names[sid],account_sid=sid,message=message,group_name='',event_id=None,persistent=active))
    for row in expiry_months:
        if row['account'] in names and row['month'] in monthly:
            monthly[row['month']]['expired']+=row['total']
            if row['month']==months[-1]:
                ranking[row['account']]['expired']+=row['total']
    ranked=[]
    for item in ranking.values():
        item['total']=item['access']+item['lockouts']+item['expired']
        if item['total']:
            ranked.append(item)
    ranked.sort(key=lambda item:(-item['total'],-item['lockouts'],item['account_name'].casefold(),item['account_sid']))
    alerts.sort(key=lambda row:row['occurred_at_utc'] or '',reverse=True)
    message='' if fresh else 'Coleta indisponível ou encerrada; exibindo os últimos registros conhecidos.'
    if fresh and health.get('coverage',{}).get('gaps'):
        message='Há lacunas registradas no histórico; os registros recentes continuam acompanhados.'
    elif fresh and health.get('coverage',{}).get('recovering_ranges'):
        message='Histórico em recuperação; os registros recentes continuam acompanhados.'
    return dict(enabled=True,accounts=accounts,alerts=alerts[:500],monthly_summary={'months':list(monthly.values()),'coverage_complete':False,
                'account_ranking':{'month':months[-1],'accounts':ranked[:5]}},
                updated_at_utc=now.isoformat(),health=health,status={'database_mode':'dry_run','backend':'v2'},
                health_message=message)


def read_projection(root, *, now):
    path=Path(root)/'published'/'monitor.json'
    if path.stat().st_size>16*1024**2:
        raise ValueError('projection size exceeded')
    body=json.loads(path.read_text(encoding='utf-8'))
    try:
        health=read_health(Path(root)/'health.json',now=now)
    except (OSError,ValueError,KeyError):
        health={'status':'unavailable','stale':True}
    return refresh_projection(body,health=health,now=now)


def refresh_projection(body, *, health, now):
    """Re-evaluate freshness and expiry for either persisted projection transport."""
    body['health']=health
    if body['health'].get('stale') or body['health'].get('publication',{}).get('status')=='failed' or body['health'].get('status') not in {'running','capturing','capturing_with_gaps','recovering'}:
        body['health_message']='Coleta indisponível ou encerrada; exibindo os últimos registros conhecidos.'
        for account in body['accounts']:
            account['access_data_available']=False
    for account in body.get('accounts',[]):
        previous=account.get('password_expiry') or {}
        if previous.get('expires_at_utc') and previous.get('status')!='unavailable':
            state={'expires_at':previous['expires_at_utc'],'last_set':previous.get('password_last_set_utc'),
                   'checked_at':previous.get('checked_at_utc'),'last_success':previous.get('last_success_at_utc')}
            account['password_expiry']=password_view(state,now)
    generated=datetime.fromisoformat(body['updated_at_utc'])
    if (now-generated).total_seconds()>90 or (now-generated).total_seconds() < -5:
        body['health']=dict(body.get('health',{}),stale=True,status='heartbeat_expired')
        body['health_message']='Monitoramento sem atualização recente; exibindo os últimos registros conhecidos.'
        for account in body['accounts']:
            account['access_data_available']=False
    return body


def account_details(root, sid, *, offset=0, limit=20, source=None):
    if type(offset) is not int or not 0<=offset<=10000 or type(limit) is not int or not 1<=limit<=100:
        raise ValueError('invalid detail page')
    result={}
    with source.database('effects') if source is not None else read_database(Path(root)/'effects.db',0x41444532,(2,)) as connection:
        for kind,label in (('authentication','authentications'),('lockout','lockouts')):
            rows=connection.execute('SELECT * FROM event_details WHERE account_id=? AND kind=? ORDER BY occurred_at DESC,event_key DESC LIMIT ? OFFSET ?',
                                    (sid,kind,offset+limit+1 if kind=='lockout' else limit+1,0 if kind=='lockout' else offset)).fetchall()
            values=[]
            for row in rows if kind=='lockout' else rows[:limit]:
                item=json.loads(row['fields_json'])
                item.update(event_id=row['event_id'],outcome=row['outcome'],occurred_at_utc=row['occurred_at'],kind=str(row['event_id']))
                values.append(item)
            result[label]=values
            if kind=='authentication':
                result['has_more']=len(rows)>limit
    if source is not None or (Path(root)/'directory.db').exists():
        with source.database('directory') if source is not None else read_database(Path(root)/'directory.db',0x41445432,(1,2)) as connection:
            version=connection.execute('PRAGMA user_version').fetchone()[0]
            if version==2:
                for row in connection.execute("SELECT finished_at,result FROM query_audit WHERE account=? AND kind='lockout' ORDER BY finished_at DESC LIMIT ?",(sid,offset+limit+1)):
                    result['lockouts'].append({'occurred_at_utc':row[0],'kind':{'locked':'ad_locked','unlocked':'ad_unlocked'}.get(row[1],'ad_unavailable'),'source_server':None})
    result['lockouts'].sort(key=lambda row:row['occurred_at_utc'],reverse=True)
    result['has_more']=result.get('has_more',False) or len(result['lockouts'])>offset+limit
    result['lockouts']=result['lockouts'][offset:offset+limit]
    return dict(result,offset=offset,limit=limit)
