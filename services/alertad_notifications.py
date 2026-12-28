"""Adapter somente leitura entre o AlertAD e o sino do Sentinel."""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Mapping
from urllib.parse import urlencode

from services.alertad_v1.src.alertad.sentinel_read import SentinelAlertReader


_TRUE_VALUES = frozenset({"1", "true", "yes", "on", "sim"})
_FALSE_VALUES = frozenset({"0", "false", "no", "off", "nao", "não", ""})


def _common_name(value: object) -> str:
    """Reduz um DN LDAP ao CN inicial sem expor sua hierarquia."""
    raw_value = str(value or "").strip()
    if not raw_value.casefold().startswith("cn="):
        return raw_value or "Não informado"

    common_name: list[str] = []
    escaped = False
    for character in raw_value[3:]:
        if escaped:
            common_name.append(character)
            escaped = False
        elif character == "\\":
            escaped = True
        elif character == ",":
            break
        else:
            common_name.append(character)
    if escaped:
        common_name.append("\\")
    return "".join(common_name).strip() or "Não informado"


def _boolean(value: object, *, name: str) -> bool:
    if isinstance(value, bool):
        return value
    normalized = str(value or "").strip().casefold()
    if normalized in _TRUE_VALUES:
        return True
    if normalized in _FALSE_VALUES:
        return False
    raise ValueError(f"{name} deve ser booleano")


def _integer(value: object, *, name: str, default: int) -> int:
    if value in (None, ""):
        return default
    if isinstance(value, bool):
        raise ValueError(f"{name} deve ser inteiro")
    try:
        result = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} deve ser inteiro") from exc
    if not 1 <= result <= 500:
        raise ValueError(f"{name} deve estar entre 1 e 500")
    return result


@dataclass(frozen=True)
class AlertADNotificationSettings:
    enabled: bool = False
    database_path: Path | None = None
    recent_limit: int = 100

    @classmethod
    def from_external_config(
        cls,
        environment_config: Mapping[str, object] | None,
        *,
        environ: Mapping[str, str] | None = None,
    ) -> "AlertADNotificationSettings":
        config = environment_config if isinstance(environment_config, Mapping) else {}
        raw_section = config.get("alertad", {})
        section = raw_section if isinstance(raw_section, Mapping) else {}
        external = environ if environ is not None else os.environ

        enabled_value = external.get(
            "SENTINEL_ALERTAD_ENABLED",
            section.get("enabled", False),
        )
        enabled = _boolean(enabled_value, name="alertad.enabled")
        path_value = external.get(
            "SENTINEL_ALERTAD_SQLITE_PATH",
            section.get("sqlite_path"),
        )
        limit_value = external.get(
            "SENTINEL_ALERTAD_RECENT_LIMIT",
            section.get("recent_limit", 100),
        )
        recent_limit = _integer(
            limit_value,
            name="alertad.recent_limit",
            default=100,
        )

        database_path = None
        if path_value not in (None, ""):
            database_path = Path(str(path_value).strip()).expanduser()
            if not database_path.is_absolute():
                raise ValueError("alertad.sqlite_path deve ser absoluto")
        if enabled and database_path is None:
            raise ValueError("alertad.sqlite_path é obrigatório quando habilitado")
        return cls(enabled, database_path, recent_limit)


def _notification(alert) -> dict[str, object]:
    """Seleciona explicitamente apenas campos aprovados para a API web."""
    authentication = alert.action == 'authentication'
    password = alert.action == 'password_expiry'
    title = alert.title
    url = '/admin-logins?area=ad'
    if password:
        title = 'SENTINEL | MONITORAMENTO DE CONTAS'
        validity = alert.password_expiry
        detail = (f'Senha expirada há {validity["expired_days"]} dia(s).'
                  if validity['status'] == 'expired' else
                  f'Senha expira em {validity["days_remaining"]} dia(s).')
        message = '\n'.join((detail, f'Conta: {alert.member_label}'))
        if validity.get('stale'):
            message += '\nConsulta de hoje não confirmada; exibindo a última validade conhecida.'
        url = '/admin-logins?' + urlencode({'area':'ad', 'account':alert.account_sid})
    elif authentication:
        title = 'SENTINEL | MONITORAMENTO DE CONTAS'
        kind = ('Tentativa de acesso após bloqueio'
                if alert.account_alert_kind == 'after_lockout' else alert.title)
        attempts = (str(alert.failed_events_last_hour)
                    if alert.failed_events_last_hour is not None else 'Não informado')
        message = '\n'.join((kind, f'Conta: {alert.member_label}',
                             f'Tentativas de login (1h): {attempts}'))
        if alert.account_sid:
            url = '/admin-logins?' + urlencode({'area':'ad', 'account':alert.account_sid})
    else:
        message = "\n".join(
            (
                f"Grupo: {alert.group_name}",
                f"Usuário: {_common_name(alert.member_label)}",
                f"Executor: {alert.actor_label}",
            )
        )
    return {
        "id": alert.notification_id,
        "type": "alertad",
        "severity": alert.severity,
        "icon": "bi-shield-lock-fill",
        "title": title,
        "message": message,
        "regional": "Active Directory",
        "device": alert.member_label if authentication or password else alert.group_name,
        "persistent": alert.persistent,
        "occurred_at": alert.occurred_at_utc,
        "url": url,
    }


def _notification_order(notice):
    try:
        instant = datetime.fromisoformat((notice.get('occurred_at') or '').replace('Z', '+00:00'))
        if instant.utcoffset() is None:
            raise ValueError('timezone required')
        instant = instant.astimezone(timezone.utc)
    except (AttributeError, TypeError, ValueError, OverflowError):
        instant = datetime.min.replace(tzinfo=timezone.utc)
    return instant, str(notice.get('id') or '')


def load_alertad_notifications(
    environment_config: Mapping[str, object] | None,
    *,
    authorized: bool,
    logger=None,
    reader_factory=None,
    environ: Mapping[str, str] | None = None,
    now=None,
) -> list[dict[str, object]]:
    """Carrega alertas sem expor estado, erro ou metadado a não operadores."""
    if not authorized:
        return []

    try:
        if reader_factory is None:
            from services.alertad_v1_storage import reader as reader_factory
        from services import alertad_v2_bridge as v2
        root=v2.settings(environment_config,environ=environ)
        if root is not None:
            notices=list(v2.notifications(root,now=now))
            try:
                legacy=AlertADNotificationSettings.from_external_config(environment_config,environ=environ)
                if legacy.enabled:
                    notices += [_notification(alert) for alert in reader_factory(legacy.database_path).list_recent(limit=legacy.recent_limit)
                                if alert.action not in {'authentication','password_expiry'}]
            except Exception as exc:
                if logger is not None:
                    logger.warning('AlertAD group feed unavailable; reason=%s',type(exc).__name__)
            # Limit the merged timeline, not the first backend's share of it.
            return sorted(notices, key=_notification_order, reverse=True)[:100]
        settings = AlertADNotificationSettings.from_external_config(
            environment_config,
            environ=environ,
        )
        if not settings.enabled:
            return []
        reader = reader_factory(settings.database_path)
        active_reader = getattr(reader, 'list_password_expiry_notices', None)
        options = {'limit': settings.recent_limit}
        if now is not None:
            options['now'] = now
        active = list(active_reader(**options)) if callable(active_reader) else []
        return [_notification(alert) for alert in active] + [
            _notification(alert)
            for alert in reader.list_recent(limit=settings.recent_limit)
        ][:max(settings.recent_limit - len(active), 0)]
    except Exception as exc:
        if logger is not None:
            logger.warning(
                "AlertAD indisponivel para o sino; reason=%s",
                type(exc).__name__,
            )
        return []
