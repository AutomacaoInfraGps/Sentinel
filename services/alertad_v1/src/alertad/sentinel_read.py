from __future__ import annotations

import sqlite3
import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from .models import ACCOUNT_ALERT_TITLES
from .access_policy import access_alerts_exempt
from .formatting import _brasilia_timezone
from .password_expiry import STATE_PREFIX, WARNING_DAYS, expiry_view

from .persistence import (
    CURRENT_SCHEMA_VERSION,
    CURRENT_SNAPSHOT_VERSION,
    _ensure_local_database_path,
)


@dataclass(frozen=True)
class SentinelAlert:
    """Projeção sanitizada de um alerta para consumidores somente leitura."""

    notification_id: str
    alert_id: str
    severity: str
    title: str
    message: str
    action: str
    group_name: str
    member_label: str
    actor_label: str
    source_computer: str
    event_id: int
    event_record_id: int
    occurred_at_utc: str
    received_at_utc: str
    account_sid: str | None = None
    account_alert_kind: str | None = None
    failed_events_last_hour: int | None = None
    password_expiry: dict | None = None
    persistent: bool = False


@dataclass(frozen=True)
class SentinelAlertStatus:
    schema_version: int
    database_mode: str
    events: int
    pending_deliveries: int
    failed_deliveries: int
    open_occurrences: int
    latest_checkpoint_at_utc: str | None


class SentinelAlertReader:
    """Acesso SQLite estritamente somente leitura para o front do Sentinel."""

    def __init__(self, database_path: str | Path) -> None:
        self.database_path = Path(database_path).resolve(strict=False)
        _ensure_local_database_path(self.database_path)
        if not self.database_path.is_file():
            raise ValueError(f"Banco AlertAD não encontrado: {self.database_path}")
        try:
            links = int(self.database_path.stat().st_nlink)
        except OSError as exc:
            raise ValueError("Não foi possível validar o banco AlertAD") from exc
        if links != 1:
            raise ValueError("Banco AlertAD com identidade física ambígua")

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(
            f"{self.database_path.as_uri()}?mode=ro",
            uri=True,
            timeout=5,
        )
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA query_only = ON")
        connection.execute("PRAGMA busy_timeout = 5000")
        version = int(connection.execute("PRAGMA user_version").fetchone()[0])
        if version != CURRENT_SCHEMA_VERSION:
            connection.close()
            raise RuntimeError(
                f"Schema AlertAD incompatível: {version}; esperado: "
                f"{CURRENT_SCHEMA_VERSION}"
            )
        return connection

    @staticmethod
    def _member_label(row: sqlite3.Row) -> str:
        account = str(row["directory_account_name"] or "").strip()
        domain = str(row["directory_domain_name"] or "").strip()
        if account:
            return f"{domain}\\{account}" if domain else account
        member_name = str(row["member_name"] or "").strip()
        if member_name and member_name != "-":
            return member_name
        return str(row["member_sid"] or "").strip()

    @staticmethod
    def _actor_label(row: sqlite3.Row) -> str:
        name = str(row["subject_user_name"] or "").strip()
        domain = str(row["subject_domain_name"] or "").strip()
        if name:
            return f"{domain}\\{name}" if domain else name
        sid = str(row["subject_user_sid"] or "").strip()
        return sid or "Não informado"

    def list_recent(self, *, limit: int = 100, offset: int = 0) -> tuple[SentinelAlert, ...]:
        self._page(limit, offset)

        connection = self._connect()
        try:
            rows = connection.execute(
                """
                SELECT
                    event_key, event_id, action, event_record_id,
                    source_computer, time_created_utc, target_user_name,
                    member_sid, member_name, subject_user_sid,
                    subject_user_name, subject_domain_name, alert_message,
                    directory_account_name, directory_domain_name,
                    received_at_utc,
                    a.kind AS account_alert_kind, a.severity AS account_alert_severity
                FROM events LEFT JOIN account_alerts a USING (event_key)
                WHERE snapshot_version = ?
                  AND alert_message IS NOT NULL
                  AND trim(alert_message) <> ''
                  AND (a.kind IS NULL OR a.kind NOT LIKE 'password_%')
                ORDER BY time_created_utc DESC, event_key DESC
                LIMIT ? OFFSET ?
                """,
                (CURRENT_SNAPSHOT_VERSION, limit, offset),
            ).fetchall()
            account_context = {
                str(row['event_key']): self._account_alert_context(connection, row)
                for row in rows if row['action'] == 'authentication'
            }
        finally:
            connection.close()

        alerts = []
        for row in rows:
            event_key = str(row["event_key"])
            action = str(row["action"] or "")
            if action not in {"add", "remove", "authentication"}:
                raise RuntimeError("Snapshot AlertAD contém ação inválida")
            title = (ACCOUNT_ALERT_TITLES[str(row['account_alert_kind'])] if action == 'authentication' else {
                "add": "Usuário adicionado a grupo crítico",
                "remove": "Usuário removido de grupo crítico",
            }[action])
            alerts.append(
                SentinelAlert(
                    notification_id=f"alertad:{event_key}",
                    alert_id=event_key[:12],
                    severity=str(row['account_alert_severity']) if action == 'authentication' else 'critical',
                    title=title,
                    message=str(row["alert_message"]),
                    action=action,
                    group_name='' if action == 'authentication' else str(row["target_user_name"]),
                    member_label=self._member_label(row),
                    actor_label=self._actor_label(row),
                    source_computer=str(row["source_computer"]),
                    event_id=int(row["event_id"]),
                    event_record_id=int(row["event_record_id"]),
                    occurred_at_utc=str(row["time_created_utc"]),
                    received_at_utc=str(row["received_at_utc"]),
                    **account_context.get(event_key, {}),
                )
            )
        return tuple(alerts)

    def list_password_expiry_notices(self, *, now=None, limit=100) -> tuple[SentinelAlert, ...]:
        """Aviso atual por ciclo de senha; registros de envio não duplicam o sino."""
        self._page(limit, 0)
        now = now or datetime.now(timezone.utc)
        connection = self._connect()
        try:
            rows = connection.execute('''SELECT a.account_sid, a.account_name, m.value
                FROM monitored_accounts a JOIN runtime_metadata m
                ON m.key=? || a.account_sid WHERE a.enabled=1''', (STATE_PREFIX,)).fetchall()
        finally:
            connection.close()
        notices = []
        day = now.astimezone(_brasilia_timezone()).date().isoformat()
        for row in rows:
            state = json.loads(row['value'])
            view = expiry_view(dict(state, error=None), now)
            if view['status'] != 'expired' and not (
                view['status'] == 'valid' and 1 <= view['days_remaining'] <= max(WARNING_DAYS)
            ):
                continue
            view['stale'] = bool(state.get('error')) or state.get('attempt_day') != day
            expired = view['status'] == 'expired'
            at = state['expires_at_utc'] if expired else state['last_success_at_utc']
            notices.append(SentinelAlert(
                notification_id='alertad:password:' + state['cycle'], alert_id=state['cycle'][:12],
                severity='critical' if expired else 'warning',
                title='Senha expirada' if expired else 'Senha próxima do vencimento', message='',
                action='password_expiry', group_name='', member_label=row['account_name'],
                actor_label='', source_computer='', event_id=0, event_record_id=0,
                occurred_at_utc=at, received_at_utc=state['last_success_at_utc'],
                account_sid=row['account_sid'], password_expiry=view, persistent=True))
        notices.sort(key=lambda item: (item.severity != 'critical', item.occurred_at_utc, item.member_label))
        return tuple(notices[:limit])

    @staticmethod
    def _account_alert_context(connection: sqlite3.Connection, row: sqlite3.Row) -> dict:
        at = datetime.fromisoformat(row['time_created_utc'])
        start = (at - timedelta(hours=1)).isoformat()
        sid = str(row['member_sid'])
        failures = connection.execute('''SELECT COUNT(*) FROM authentication_events
            WHERE account_sid=? AND outcome='failure'
              AND occurred_at_utc>? AND occurred_at_utc<=?''',
            (sid, start, at.isoformat())).fetchone()[0]
        return dict(account_sid=sid, account_alert_kind=str(row['account_alert_kind']),
                    failed_events_last_hour=int(failures))

    @staticmethod
    def _page(limit: int, offset: int) -> None:
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 500:
            raise ValueError('limit deve estar entre 1 e 500')
        if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
            raise ValueError('offset deve ser inteiro não negativo')

    def list_authentications(
        self, *, account_sid: str | None = None, limit: int = 100, offset: int = 0,
    ) -> tuple[dict, ...]:
        self._page(limit, offset)
        connection = self._connect()
        try:
            rows = connection.execute('''SELECT * FROM authentication_events
                WHERE (? IS NULL OR account_sid=?)
                ORDER BY occurred_at_utc DESC, event_key DESC LIMIT ? OFFSET ?''',
                (account_sid, account_sid, limit, offset)).fetchall()
            return tuple(dict(row, signals=json.loads(row['signals_json'])) for row in rows)
        finally:
            connection.close()

    def list_accounts(
        self, *, now: datetime | None = None, limit: int = 100, offset: int = 0,
    ) -> tuple[dict, ...]:
        self._page(limit, offset)
        now = now or datetime.now(timezone.utc)
        if now.tzinfo is None:
            raise ValueError('now deve possuir fuso horário')
        now = now.astimezone(timezone.utc)
        start = (now - timedelta(hours=1)).isoformat()
        day_start = now.astimezone(_brasilia_timezone()).replace(
            hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc).isoformat()
        connection = self._connect()
        try:
            accounts = connection.execute('''SELECT a.*, l.locked_out,
                l.state_at_utc AS lockout_state_at_utc, l.next_check_at_utc, l.checked_at_utc,
                l.check_error FROM monitored_accounts a
                LEFT JOIN account_lockouts l USING (account_sid)
                WHERE a.enabled=1 ORDER BY a.account_name COLLATE NOCASE, a.account_sid
                LIMIT ? OFFSET ?''', (limit, offset)).fetchall()
            result = []
            for account in accounts:
                password_row = connection.execute(
                    'SELECT value FROM runtime_metadata WHERE key=?',
                    (STATE_PREFIX + account['account_sid'],)).fetchone()
                password = expiry_view(json.loads(password_row['value']) if password_row else None, now)
                counts = connection.execute('''SELECT event_id, outcome, COUNT(*) AS total,
                    SUM(CASE WHEN occurred_at_utc>? THEN 1 ELSE 0 END) AS recent
                    FROM authentication_events WHERE account_sid=? AND occurred_at_utc>=?
                      AND occurred_at_utc<=? GROUP BY event_id, outcome''',
                    (start, account['account_sid'], min(start, day_start), now.isoformat())).fetchall()
                failures = max((row['recent'] for row in counts if row['outcome'] == 'failure'), default=0)
                day_counts = connection.execute('''SELECT outcome, event_id, COUNT(*) AS total,
                    SUM(after_lockout) AS after_lockout FROM authentication_events
                    WHERE account_sid=? AND occurred_at_utc>=? AND occurred_at_utc<=?
                    GROUP BY outcome, event_id''',
                    (account['account_sid'], day_start, now.isoformat())).fetchall()
                last = connection.execute('''SELECT MAX(occurred_at_utc) FROM authentication_events
                    WHERE account_sid=? AND occurred_at_utc<=?''',
                    (account['account_sid'], now.isoformat())).fetchone()[0]
                origin = connection.execute('''SELECT ip_address, workstation, source_computer
                    FROM authentication_events WHERE account_sid=? AND occurred_at_utc<=?
                    ORDER BY occurred_at_utc DESC, event_key DESC LIMIT 1''',
                    (account['account_sid'], now.isoformat())).fetchone()
                signals = connection.execute('''SELECT DISTINCT signals_json FROM authentication_events
                    WHERE account_sid=? AND occurred_at_utc>=? AND occurred_at_utc<=?''',
                    (account['account_sid'], day_start, now.isoformat())).fetchall()
                result.append(dict(account,
                    password_expiry=password,
                    access_alerts_exempt=access_alerts_exempt(account['account_name']),
                    failures_last_hour=failures,
                    severity='critical' if account['locked_out'] or (failures >= 3 and not access_alerts_exempt(account['account_name'])) else 'warning' if failures >= 2 and not access_alerts_exempt(account['account_name']) else 'normal',
                    events_today=sum(row['total'] for row in day_counts),
                    success_events_today=sum(row['total'] for row in day_counts if row['outcome'] == 'success'),
                    failure_events_today=sum(row['total'] for row in day_counts if row['outcome'] == 'failure'),
                    after_lockout_events_today=sum(row['after_lockout'] for row in day_counts),
                    event_counts_today=[dict(row) for row in day_counts],
                    signals=sorted({signal for row in signals for signal in json.loads(row['signals_json'])}),
                    last_authentication_at_utc=last,
                    last_origin=(origin['ip_address'] or origin['workstation'] or origin['source_computer']) if origin else None,
                    counting_method='maximum_per_event_id',
                ))
            return tuple(result)
        finally:
            connection.close()

    def list_lockout_history(
        self, *, account_sid: str | None = None, limit: int = 100, offset: int = 0,
    ) -> tuple[dict, ...]:
        self._page(limit, offset)
        connection = self._connect()
        try:
            return tuple(dict(row) for row in connection.execute('''SELECT * FROM lockout_history
                WHERE (? IS NULL OR account_sid=?)
                ORDER BY occurred_at_utc DESC, entry_key DESC LIMIT ? OFFSET ?''',
                (account_sid, account_sid, limit, offset)))
        finally:
            connection.close()

    def monthly_summary(self, *, now: datetime | None = None) -> dict:
        """Alertas persistidos, sem inferir meses completos a partir de ausência de linhas."""
        now = now or datetime.now(timezone.utc)
        local = now.astimezone(_brasilia_timezone())
        months = []
        for delta in range(5, -1, -1):
            index = local.year * 12 + local.month - 1 - delta
            months.append(f'{index // 12:04d}-{index % 12 + 1:02d}')
        start = datetime.fromisoformat(months[0] + '-01').replace(
            tzinfo=_brasilia_timezone()).astimezone(timezone.utc).isoformat()
        connection = self._connect()
        try:
            rows = connection.execute('''SELECT e.time_created_utc, a.kind, m.account_name
                FROM account_alerts a JOIN events e USING(event_key)
                JOIN monitored_accounts m ON m.account_sid=e.member_sid
                WHERE m.enabled=1 AND e.time_created_utc>=? AND e.time_created_utc<=?
                  AND a.kind IN ('preventive','critical','after_lockout','public_origin','locked','password_expired')''',
                (start, now.astimezone(timezone.utc).isoformat())).fetchall()
            coverage = connection.execute('''SELECT MIN(occurred_at_utc), MAX(occurred_at_utc)
                FROM authentication_events WHERE occurred_at_utc<=?''',
                (now.astimezone(timezone.utc).isoformat(),)).fetchone()
        finally:
            connection.close()
        buckets = {month: dict(month=month, access=0, lockouts=0, expired=0) for month in months}
        for row in rows:
            month = datetime.fromisoformat(row['time_created_utc']).astimezone(_brasilia_timezone()).strftime('%Y-%m')
            if month not in buckets:
                continue
            kind = row['kind']
            if kind not in {'locked', 'password_expired'} and access_alerts_exempt(row['account_name']):
                continue
            key = 'lockouts' if kind == 'locked' else 'expired' if kind == 'password_expired' else 'access'
            buckets[month][key] += 1
        return dict(months=list(buckets.values()), first_event_at_utc=coverage[0],
                    last_event_at_utc=coverage[1], coverage_complete=False)

    def status(self) -> SentinelAlertStatus:
        connection = self._connect()
        try:
            mode_row = connection.execute(
                "SELECT value FROM runtime_metadata WHERE key = 'database_mode'"
            ).fetchone()
            if mode_row is None:
                raise RuntimeError("Modo do banco AlertAD não encontrado")
            counts = connection.execute(
                """
                SELECT
                    (SELECT count(*) FROM events) AS events,
                    (SELECT count(*) FROM deliveries WHERE status = 'pending')
                        AS pending_deliveries,
                    (SELECT count(*) FROM deliveries WHERE status = 'failed')
                        AS failed_deliveries,
                    (SELECT count(*) FROM operational_occurrences
                        WHERE resolved_at_utc IS NULL) AS open_occurrences,
                    (SELECT max(updated_at_utc) FROM collection_checkpoints)
                        AS latest_checkpoint_at_utc
                """
            ).fetchone()
        finally:
            connection.close()
        return SentinelAlertStatus(
            schema_version=CURRENT_SCHEMA_VERSION,
            database_mode=str(mode_row["value"]),
            events=int(counts["events"]),
            pending_deliveries=int(counts["pending_deliveries"]),
            failed_deliveries=int(counts["failed_deliveries"]),
            open_occurrences=int(counts["open_occurrences"]),
            latest_checkpoint_at_utc=(
                str(counts["latest_checkpoint_at_utc"])
                if counts["latest_checkpoint_at_utc"] is not None
                else None
            ),
        )
