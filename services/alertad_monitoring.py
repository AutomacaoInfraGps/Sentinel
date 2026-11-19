"""Consultas do monitor de contas; não inicia worker nem consulta o AD."""
from dataclasses import asdict
from datetime import datetime, timezone

from services.alertad_notifications import AlertADNotificationSettings
from services.alertad_v1.src.alertad.sentinel_read import SentinelAlertReader


def monitor_data(config, *, authorized, sid=None, offset=0, limit=20,
                 reader_factory=SentinelAlertReader, environ=None, now=None):
    if not authorized:
        raise PermissionError('Acesso não autorizado')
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
