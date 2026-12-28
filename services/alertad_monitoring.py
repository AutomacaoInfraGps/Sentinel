"""Leitura do monitor e registro de pedidos; não inicia worker nem consulta o AD."""
from dataclasses import asdict
from datetime import datetime, timezone

from services.alertad_notifications import AlertADNotificationSettings
from services.alertad_v1.src.alertad.sentinel_read import SentinelAlertReader
from services.alertad_v1.src.alertad.manual_refresh import request_refresh, refresh_status


def manual_refresh_data(config, *, authorized, request_id=None, environ=None, now=None,
                        refresh_backend=None):
    """Escreve somente o pedido; AD e entregas continuam sob a identidade do worker."""
    if not authorized:
        raise PermissionError('Acesso não autorizado')
    from services import alertad_v2_bridge as v2
    root=v2.settings(config,environ=environ)
    if root is not None:
        return v2.refresh(root,request_id=request_id,now=now)
    settings = AlertADNotificationSettings.from_external_config(config, environ=environ)
    if not settings.enabled:
        return {'status': 'disabled'}
    if refresh_backend is not None:
        return refresh_backend(settings.database_path,request_id=request_id,now=now)
    if request_id is not None:
        return refresh_status(settings.database_path, request_id, now=now)
    return request_refresh(settings.database_path, now=now)


def monitor_data(config, *, authorized, sid=None, offset=0, limit=20,
                 reader_factory=SentinelAlertReader, environ=None, now=None):
    if not authorized:
        raise PermissionError('Acesso não autorizado')
    from services import alertad_v2_bridge as v2
    root=v2.settings(config,environ=environ)
    if root is not None:
        return v2.monitor(root,now=now,sid=sid,offset=offset,limit=limit)
    if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
        raise ValueError('Página inválida')
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
        raise ValueError('Limite inválido')
    settings = AlertADNotificationSettings.from_external_config(config, environ=environ)
    if not settings.enabled:
        return {'enabled': False, 'accounts': [], 'alerts': [], 'has_more': False}
    reader = reader_factory(settings.database_path)
    if sid is not None:
        # Somente contas habilitadas no escopo podem ser consultadas pela tela.
        accounts = _accounts(reader, now)
        if sid not in {account['account_sid'] for account in accounts}:
            raise LookupError('Conta fora do escopo ativo')
        authentications = reader.list_authentications(account_sid=sid, limit=limit+1, offset=offset)
        lockouts = reader.list_lockout_history(account_sid=sid, limit=limit+1, offset=offset)
        return {
            'authentications': list(authentications[:limit]),
            'lockouts': list(lockouts[:limit]),
            'has_more': len(authentications) > limit or len(lockouts) > limit,
            'offset': offset, 'limit': limit,
        }
    accounts = _accounts(reader, now)
    alerts = reader.list_recent(limit=limit + 1, offset=offset)
    return {
        'enabled': True, 'accounts': accounts,
        'monthly_summary': reader.monthly_summary(now=now),
        'alerts': [asdict(alert) for alert in alerts[:limit]],
        'has_more': len(alerts) > limit, 'offset': offset,
        'status': asdict(reader.status()),
        'updated_at_utc': (now or datetime.now(timezone.utc)).isoformat(),
    }


def _accounts(reader, now):
    accounts = []
    while True:
        page = reader.list_accounts(now=now, limit=500, offset=len(accounts))
        accounts.extend(page)
        if len(page) < 500:
            return accounts
