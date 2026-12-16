"""Exceções de avisos de acesso; não excluem eventos nem controles de senha/bloqueio."""

ACCESS_ALERT_KINDS = frozenset({'preventive', 'critical', 'after_lockout', 'public_origin'})


def access_alerts_exempt(account_name: str) -> bool:
    return str(account_name or '').strip().casefold() == 'fortinet'
