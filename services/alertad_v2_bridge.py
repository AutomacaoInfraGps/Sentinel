"""Opt-in Sentinel adapter. No worker, AD or delivery process is started here."""
from datetime import datetime,timezone
import os
from pathlib import Path
from urllib.parse import urlencode

from services.alertad_v2.src.alertad_v2.web_projection import read_projection,account_details
from services.alertad_v2.src.alertad_v2.mailbox import CommandMailbox
from services.alertad_v2.src.alertad_v2.contracts import ScopeAccessError


def settings(config,*,environ=None):
    config=config if isinstance(config,dict) else {}
    section=config.get('alertad_v2',{})
    if not isinstance(section,dict):
        raise ValueError('invalid V2 configuration')
    external=environ if environ is not None else os.environ
    enabled=external.get('SENTINEL_ALERTAD_V2_ENABLED',section.get('enabled',False))
    if str(enabled).casefold() not in {'true','false','1','0',''}:
        raise ValueError('invalid V2 enabled flag')
    if str(enabled).casefold() not in {'true','1'}:
        return None
    value=external.get('SENTINEL_ALERTAD_V2_STATE_DIR',section.get('state_dir',''))
    if not value or not Path(value).is_absolute():
        raise ValueError('absolute V2 state directory required')
    return Path(value)


def monitor(root,*,now=None,sid=None,offset=0,limit=20):
    if type(offset) is not int or offset<0 or type(limit) is not int or not 1<=limit<=100:
        raise ValueError('invalid V2 page')
    now=now or datetime.now(timezone.utc)
    body=read_projection(root,now=now)
    return monitor_body(body,sid=sid,offset=offset,limit=limit,
        details=lambda account:account_details(root,account,offset=offset,limit=limit))


def monitor_body(body, *, sid=None, offset=0, limit=20, details=None):
    if type(offset) is not int or offset<0 or type(limit) is not int or not 1<=limit<=100:
        raise ValueError('invalid V2 page')
    if sid is not None:
        if sid not in {row['account_sid'] for row in body['accounts']}:
            raise ScopeAccessError('account outside active scope')
        return details(sid)
    alerts=body['alerts']
    body=dict(body,alerts=alerts[offset:offset+limit],has_more=len(alerts)>offset+limit,offset=offset)
    return body


def notifications(root,*,now=None,limit=100):
    body=read_projection(root,now=now or datetime.now(timezone.utc))
    return notification_items(body,limit=limit)


def notification_items(body, *, limit=100):
    result=[]
    for alert in body['alerts'][:limit]:
        result.append(dict(id=alert['notification_id'],type='alertad',severity=alert['severity'],
            icon='bi-shield-lock-fill',title='SENTINEL | MONITORAMENTO DE CONTAS',message=alert['message'],
            regional='Active Directory',device=alert['member_label'],persistent=alert.get('persistent',False),
            occurred_at=alert['occurred_at_utc'],url='/admin-logins?'+urlencode({'area':'ad','account':alert['account_sid']})))
    return result


def refresh(root,*,request_id=None,now=None):
    now=now or datetime.now(timezone.utc)
    body=read_projection(root,now=now)
    with CommandMailbox(Path(root)/'web_commands'/'commands.db') as mailbox:
        if request_id is not None:
            result=mailbox.status(request_id,now=now)
        elif body.get('health',{}).get('status') not in {'running','capturing','capturing_with_gaps','recovering'} or body.get('health',{}).get('stale'):
            return {'status':'unavailable','message':'AD: worker encerrado ou indisponível.'}
        elif body.get('health',{}).get('directory',{}).get('status') in {'failed','stopped','health_unavailable'}:
            return {'status':'unavailable','message':'AD: executor de consultas indisponível.'}
        else:
            result=mailbox.request(tuple(row['account_sid'] for row in body['accounts']),now=now)
    return dict(result,poll_timeout_seconds=900)
