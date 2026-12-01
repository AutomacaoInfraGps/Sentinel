"""Validade de senhas: consulta diária e entregas persistidas por vencimento."""
from __future__ import annotations

import hashlib
import json
import logging
from datetime import datetime, timezone

from .directory import DirectoryPermanentError, DirectoryTemporaryError
from .formatting import _brasilia_timezone
from .manual_refresh import claim_refresh, finish_refresh


LOGGER = logging.getLogger(__name__)
STATE_PREFIX = 'password_expiry:v1:'
WARNING_DAYS = frozenset({14, 7, 3, 2, 1})


def _key(value: str) -> str:
    return hashlib.sha256(value.encode('utf-8')).hexdigest()


def _read(connection, key):
    row = connection.execute('SELECT value FROM runtime_metadata WHERE key=?', (key,)).fetchone()
    return json.loads(row['value']) if row is not None else None


def _write(connection, key, value):
    connection.execute('''INSERT INTO runtime_metadata(key,value) VALUES (?,?)
        ON CONFLICT(key) DO UPDATE SET value=excluded.value''',
        (key, json.dumps(value, ensure_ascii=False)))


def expiry_view(state: dict | None, now: datetime) -> dict:
    """Projeta datas persistidas sem consultar AD nem alterar o banco."""
    if not state:
        return {'status': 'not_checked'}
    result = {key: state.get(key) for key in
              ('checked_at_utc', 'last_success_at_utc', 'expires_at_utc',
               'password_last_set_utc', 'cycle')}
    if state.get('error'):
        return dict(result, status='unavailable')
    if state.get('never_expires'):
        return dict(result, status='never_expires')
    if state.get('must_change'):
        return dict(result, status='must_change')
    if not state.get('expires_at_utc'):
        return dict(result, status='unavailable')
    expiry = datetime.fromisoformat(state['expires_at_utc'])
    zone = _brasilia_timezone()
    delta = (expiry.astimezone(zone).date() - now.astimezone(zone).date()).days
    return dict(result, status='expired' if now >= expiry else 'valid',
                days_remaining=max(delta, 0), expired_days=max(-delta, 0))


class PasswordExpiryMonitor:
    """Uma tentativa AD por conta/dia, inclusive após erro ou reinicialização.

    Usa entradas versionadas de runtime_metadata, já existente no esquema 7.
    As mensagens usam a fila transacional e a deduplicação já existentes.
    """

    def __init__(self, store, reader, *, deliveries_enabled=False):
        self.store = store
        self.reader = reader
        self.deliveries_enabled = deliveries_enabled

    def _claim_day(self, sid, day, now):
        with self.store._connection(immediate=True) as connection:
            state = _read(connection, STATE_PREFIX + sid) or {}
            if state.get('attempt_day', '') >= day:
                return False
            state.update(attempt_day=day, checked_at_utc=now.isoformat(),
                         error='query_incomplete')
            _write(connection, STATE_PREFIX + sid, state)
        return True

    def _save_result(self, sid, result, now):
        with self.store._connection(immediate=True) as connection:
            state = _read(connection, STATE_PREFIX + sid)
            if result is None:
                state['error'] = 'directory_unavailable'
            else:
                expiry = result.expires_at_utc.isoformat() if result.expires_at_utc else None
                last_set = (result.password_last_set_utc.isoformat()
                            if result.password_last_set_utc else None)
                state.update(expires_at_utc=expiry, password_last_set_utc=last_set,
                             never_expires=result.never_expires, must_change=result.must_change,
                             cycle=_key(f'{sid}|{last_set}|{expiry}'),
                             last_success_at_utc=now.isoformat(), error=None)
            _write(connection, STATE_PREFIX + sid, state)

    def run(self, accounts, now, channels):
        if now.tzinfo is None:
            raise ValueError('Consulta de validade exige horário com fuso')
        now = now.astimezone(timezone.utc)
        day = now.astimezone(_brasilia_timezone()).date().isoformat()
        manual = claim_refresh(self.store, now)
        checked = 0
        failed = 0
        for sid in accounts:
            if manual:
                # Consulta extra não modifica a data da rotina diária nem cria entregas.
                with self.store._connection(immediate=True) as connection:
                    state = _read(connection, STATE_PREFIX + sid) or {}
                    previous_cycle = state.get('cycle')
                    already_manual = state.get('manual_refresh_day') == day
                    state.update(checked_at_utc=now.isoformat(), error='query_incomplete',
                                 manual_refresh_day=day)
                    _write(connection, STATE_PREFIX + sid, state)
                try:
                    result = self.reader.read_password_expiry(sid)
                except (DirectoryTemporaryError, DirectoryPermanentError):
                    result = None
                self._save_result(sid, result, now)
                if result is not None and not already_manual:
                    with self.store._connection(immediate=True) as connection:
                        state = _read(connection, STATE_PREFIX + sid)
                        if state.get('cycle') == previous_cycle:
                            # Mesmo vencimento: mantém avisos automáticos futuros já previstos.
                            state.pop('manual_refresh_day', None)
                            _write(connection, STATE_PREFIX + sid, state)
                checked += 1
                failed += result is None
                continue
            if not self._claim_day(sid, day, now):
                continue
            with self.store._connection(immediate=True) as connection:
                state = _read(connection, STATE_PREFIX + sid)
                state.pop('manual_refresh_day', None)
                _write(connection, STATE_PREFIX + sid, state)
            try:
                result = self.reader.read_password_expiry(sid)
            except (DirectoryTemporaryError, DirectoryPermanentError):
                result = None
                LOGGER.warning('password_expiry_check_failed reason_code=directory_unavailable')
            self._save_result(sid, result, now)
            checked += 1
        if manual:
            finish_refresh(self.store, manual, now, checked=checked, failed=failed)
        elif self.deliveries_enabled:
            self._notify(accounts, now, day, tuple(channels))
        return checked

    def _enqueue(self, connection, identity, *, sid, name, kind, details, now, channels):
        if not channels:
            return
        self.store._add_account_alert(
            connection, key=_key(identity), sid=sid, name=name, kind=kind,
            severity='critical' if kind != 'password_expiring' else 'warning',
            at=now, source='', channels=channels, details=details)

    def _notify(self, accounts, now, day, channels):
        teams = tuple(c for c in channels if c == 'teams' or c.startswith('teams:'))
        email = tuple(c for c in channels if c == 'email')
        with self.store._connection(immediate=True) as connection:
            active = []
            for sid, account in accounts.items():
                state = _read(connection, STATE_PREFIX + sid)
                view = expiry_view(state, now)
                # Não reenviar informação antiga quando a consulta diária falhou.
                if (state and state.get('attempt_day') == day
                        and state.get('manual_refresh_day') != day
                        and view['status'] in {'expired', 'valid'}):
                    active.append((sid, account['SamAccountName'], state, view))
            expired = [item for item in active if item[3]['status'] == 'expired']
            summary_key = 'password_expiry:friday:' + day
            if now.astimezone(_brasilia_timezone()).weekday() == 4 and expired and email:
                if not _read(connection, summary_key):
                    details = '\n'.join(f'Conta: {name} | Expirada há {view["expired_days"]} dia(s).'
                                        for _, name, _, view in sorted(expired, key=lambda i: i[1]))
                    self._enqueue(connection, summary_key, sid='password-expiry-summary',
                                  name='Resumo semanal de senhas expiradas',
                                  kind='password_expired_summary', details=details, now=now, channels=email)
                    _write(connection, summary_key, {'created_at_utc': now.isoformat()})
                    # O resumo cobre o primeiro e-mail das contas que nele aparecem.
                    for _, _, state, _ in expired:
                        _write(connection, 'password_expiry:initial_email:' + state['cycle'], True)
            for sid, name, state, view in active:
                cycle = state['cycle']
                if view['status'] == 'expired':
                    notice_channels = teams
                    first_email_key = 'password_expiry:initial_email:' + cycle
                    if email and not _read(connection, first_email_key):
                        notice_channels += email
                        _write(connection, first_email_key, True)
                    self._enqueue(connection, f'password:{cycle}:expired:{day}', sid=sid,
                                  name=name, kind='password_expired',
                                  details=f'Senha expirada há {view["expired_days"]} dia(s).',
                                  now=now, channels=notice_channels)
                elif view['days_remaining'] in WARNING_DAYS:
                    days = view['days_remaining']
                    self._enqueue(connection, f'password:{cycle}:warning:{days}', sid=sid,
                                  name=name, kind='password_expiring',
                                  details=f'Senha expira em {days} dia(s).', now=now, channels=teams)
