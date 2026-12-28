"""Shared PostgreSQL core with closed SQL templates and isolated defaults.

Production use requires the explicit selection/provenance wrapper in
alertad_v1_storage; this base class still refuses the production database.
"""
from contextlib import contextmanager
import re

from services.alertad_v1.src.alertad.persistence import EventStore
from services.alertad_v1_core_sql import SQL_RULES

DATABASE = re.compile(r'sentinel_alertad_v1_(?:core|accounts|runtime)_[0-9]{8}_[0-9]{6}_[0-9]{3}')
MAX_ID = 2**63 - 1


class CoreError(RuntimeError):
    def __init__(self, code='indisponivel'):
        self.code = code
        super().__init__('Estado SQL do AlertAD V1 nao confirmado (' + code + ').')


class Row(dict):
    def __init__(self, columns, values):
        pairs = [(name, value) for name, value in zip(columns, values) if name != 'source_order']
        super().__init__(pairs)
        self.values_tuple = tuple(value for _, value in pairs)

    def __getitem__(self, key):
        return self.values_tuple[key] if type(key) is int else super().__getitem__(key)


class Result:
    def __init__(self, count, rows):
        self.rowcount = count
        self.rows = rows
        self.offset = 0

    def fetchone(self):
        if self.offset >= len(self.rows):
            return None
        row = self.rows[self.offset]
        self.offset += 1
        return row

    def fetchall(self):
        rows = self.rows[self.offset:]
        self.offset = len(self.rows)
        return rows

    def __iter__(self):
        return iter(self.fetchall())


class Connection:
    def __init__(self, db, *, writable):
        self.db, self.writable = db, writable

    def _allocate(self, *, occurrence=False):
        column = 'occurrence_highwater' if occurrence else 'next_source_order'
        suffix = '' if occurrence else '-1'
        with self.db.cursor() as cursor:
            cursor.execute('UPDATE operacional.alertad_v1_state SET ' + column + '=' + column +
                           '+1 WHERE id=1 AND ' + column + '<%s RETURNING ' + column + suffix,
                           (MAX_ID,))
            row = cursor.fetchone()
        if row is None:
            raise CoreError('contador_esgotado')
        return row[0]

    def execute(self, statement, parameters=()):
        key = ' '.join(statement.split())
        rule = SQL_RULES.get(key)
        if rule is None:
            raise CoreError('consulta_fora_do_contrato')
        sql, insert_table, named = rule
        if not key.startswith('SELECT ') and not self.writable:
            raise CoreError('escrita_em_leitura')
        if insert_table:
            number = self._allocate(occurrence=insert_table == 'operational_occurrences')
            if named:
                parameters = {**parameters, '_source_order': number}
            else:
                prefix = (number, number) if insert_table == 'operational_occurrences' else (number,)
                parameters = prefix + tuple(parameters)
        with self.db.cursor() as cursor:
            cursor.execute(sql, parameters)
            count = cursor.rowcount
            rows = []
            if cursor.description:
                names = [column.name for column in cursor.description]
                rows = [Row(names, values) for values in cursor.fetchall()]
        return Result(count, rows)

    def executemany(self, statement, values):
        # Order and atomicity belong to the surrounding transaction.
        for parameters in values:
            self.execute(statement, parameters)


class IsolatedV1Core:
    @classmethod
    def _allowed_database(cls, database):
        return isinstance(database, str) and DATABASE.fullmatch(database) is not None

    def __init__(self, database, *, connection_factory, database_mode='production', max_delivery_attempts=6):
        if not self._allowed_database(database):
            raise CoreError('banco_nao_isolado')
        if type(max_delivery_attempts) is not int or max_delivery_attempts != 6:
            raise ValueError('O contrato V1 exige seis tentativas.')
        if database_mode not in ('production', 'dry_run'):
            raise ValueError('Modo V1 invalido.')
        self.database = database
        self.factory = connection_factory
        self.database_mode = database_mode
        self.max_delivery_attempts = max_delivery_attempts

    @contextmanager
    def _connection(self, *, immediate=False):
        db = self.factory(read_only=not immediate)
        try:
            if db.autocommit is not False:
                raise CoreError('transacao_ausente')
            with db.cursor() as cursor:
                cursor.execute('SET TRANSACTION ISOLATION LEVEL ' +
                               ('READ COMMITTED' if immediate else 'REPEATABLE READ READ ONLY'))
                cursor.execute("SET LOCAL lock_timeout='3s'")
                cursor.execute("SET LOCAL statement_timeout='15s'")
                cursor.execute('SELECT current_database(),current_user,inet_server_port()')
                if cursor.fetchone() != (self.database, 'sentinel_collector', 5433):
                    raise CoreError('identidade_divergente')
                cursor.execute('SELECT source_schema,next_source_order FROM operacional.alertad_v1_state WHERE id=1'
                               + (' FOR UPDATE' if immediate else ''))
                row = cursor.fetchone()
                if row is None or row[0] != 7 or type(row[1]) is not int or row[1] < 1:
                    raise CoreError('controle_nao_inicializado')
                cursor.execute("SELECT value FROM operacional.alertad_v1_runtime_metadata WHERE key='database_mode'")
                if cursor.fetchone() != (self.database_mode,):
                    raise CoreError('modo_divergente')
            yield Connection(db, writable=immediate)
            try:
                db.commit()
            except Exception:
                # Never rerun an operation after losing commit confirmation.
                raise CoreError('commit_incerto') from None
        except BaseException:
            try:
                db.rollback()
            except Exception:
                pass
            raise
        finally:
            db.close()

    # Retain the existing business decisions and DTOs. Only registered SQL can execute.
    _resolution_values = staticmethod(EventStore._resolution_values)
    _persisted_event_matches = staticmethod(EventStore._persisted_event_matches)
    _resolve_event_identity = classmethod(EventStore._resolve_event_identity.__func__)
    _advance_checkpoint = staticmethod(EventStore._advance_checkpoint)
    _insert_occurrence = staticmethod(EventStore._insert_occurrence)
    _to_delivery = staticmethod(EventStore._to_delivery)
    _validate_delivery_query_limit = staticmethod(EventStore._validate_delivery_query_limit)
    add_event = EventStore.add_event
    get_checkpoint = EventStore.get_checkpoint
    advance_checkpoint = EventStore.advance_checkpoint
    get_event_snapshot = EventStore.get_event_snapshot
    claim_delivery_attempt = EventStore.claim_delivery_attempt
    complete_delivery_attempt = EventStore.complete_delivery_attempt
    abandon_delivery_claim = EventStore.abandon_delivery_claim
    recover_abandoned_claims = EventStore.recover_abandoned_claims
    finalize_exhausted_uncertain = EventStore.finalize_exhausted_uncertain
    pending_deliveries = EventStore.pending_deliveries
    blocked_deliveries = EventStore.blocked_deliveries
    event_count = EventStore.event_count
    record_occurrence = EventStore.record_occurrence
    occurrence_count = EventStore.occurrence_count
    list_occurrences = EventStore.list_occurrences
    resolve_occurrence = EventStore.resolve_occurrence
    sync_monitored_accounts = EventStore.sync_monitored_accounts
    _add_account_alert = EventStore._add_account_alert
    add_authentication_event = EventStore.add_authentication_event
    add_lockout_event = EventStore.add_lockout_event
    _reconcile_lockout_attempts = staticmethod(EventStore._reconcile_lockout_attempts)
    due_lockout_checks = EventStore.due_lockout_checks
    get_lockout_state = EventStore.get_lockout_state
    finish_lockout_check = EventStore.finish_lockout_check
    status_counts = EventStore.status_counts
    operational_status = EventStore.operational_status
    record_delivery_attempt = EventStore.record_delivery_attempt
    attention_report_rows = EventStore.attention_report_rows

    def schema_version(self):
        # Every connection validates the control row; do not execute SQLite PRAGMA.
        with self._connection():
            return 7
