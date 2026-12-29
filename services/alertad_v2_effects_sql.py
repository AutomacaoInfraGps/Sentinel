"""Integrated V2 rules over closed PostgreSQL statements, dedicated isolate only."""
from contextlib import contextmanager
from decimal import Decimal
import re

from services.alertad_v2_capture_sql import CaptureSQLError, PostgresCaptureJournal, TABLE_CONTROL, CONTROL, MAX_INTEGER
from services.alertad_v2_effect_queries import QUERIES
from services.alertad_v2_schema import STORES
from services.alertad_v2.src.alertad_v2.integrated import IntegratedEffects

DATABASE = re.compile(r'sentinel_alertad_v2_(?:effects|publication|runtime|web)_[0-9]{8}_[0-9]{6}_[0-9]{3}')
MAX_READ_ROWS = 5000


class Record:
    def __init__(self, columns, values):
        pairs = [(name, value) for name, value in zip(columns, values) if name != 'source_order']
        self.names = tuple(name for name, value in pairs)
        converted = []
        for name, value in pairs:
            if isinstance(value, Decimal):
                if not value.is_finite() or value != value.to_integral_value() or not -MAX_INTEGER - 1 <= value <= MAX_INTEGER:
                    raise CaptureSQLError('valor_sql_divergente')
                value = int(value)
            converted.append(value)
        self.values = tuple(converted)

    def keys(self):
        return self.names

    def __getitem__(self, key):
        return self.values[key] if isinstance(key, (int, slice)) else self.values[self.names.index(key)]

    def __iter__(self):
        return iter(self.values)

    def __len__(self):
        return len(self.values)


class Result:
    def __init__(self, rows=(), rowcount=0):
        self.rows, self.rowcount = iter(rows), rowcount

    def fetchone(self):
        return next(self.rows, None)

    def fetchall(self):
        return list(self.rows)

    def close(self):
        pass  # Results are materialized within the bounded SQL session.

    def __iter__(self):
        return self.rows


class EffectSQLPort:
    def __init__(self, journal, *, kind='effects', queries=None, read_limit=None, batch_limit=500):
        if kind not in {'effects', 'directory', 'commands'}:
            raise ValueError('invalid store resource')
        self.journal, self.current, self.closed = journal, None, False
        self.kind, self.queries = kind, QUERIES if queries is None else queries
        self.read_limit, self.batch_limit = read_limit, batch_limit

    @contextmanager
    def session(self, *, write=False, initialized=True):
        with self.journal._cursor(write=write, resource=self.kind) as cursor:
            if initialized:
                cursor.execute('SELECT application_id,schema_version FROM ' + CONTROL + ' WHERE store_kind=%s', (self.kind,))
                store = STORES[self.kind]
                if cursor.fetchone() != (store['application_id'], store['version']):
                    raise CaptureSQLError('store_nao_inicializado')
            yield cursor

    @contextmanager
    def transaction(self):
        if self.closed or self.current is not None:
            raise CaptureSQLError('transacao_divergente')
        with self.session(write=True) as cursor:
            self.current = cursor
            try:
                yield
            finally:
                self.current = None

    def _execute(self, cursor, sql, params):
        normalized = ' '.join(sql.split())
        spec = self.queries.get(normalized)
        if spec is None:
            raise CaptureSQLError('consulta_nao_catalogada')
        native, insert = spec
        if insert:
            cursor.execute('UPDATE ' + TABLE_CONTROL + ' SET source_highwater=source_highwater+1 '
                           'WHERE store_kind=%s AND table_name=%s AND source_highwater<%s RETURNING source_highwater',
                           (self.kind, insert, MAX_INTEGER))
            order = cursor.fetchone()
            if order is None:
                raise CaptureSQLError('contador_nao_confirmado')
            params = (order[0], *params)
        read = normalized.startswith('SELECT ')
        limit = MAX_READ_ROWS if self.read_limit is None else self.read_limit
        if read and ' LIMIT ' not in native.upper():
            native += ' LIMIT ' + str(limit + 1)
        cursor.execute(native, params)
        if not read:
            return Result(rowcount=cursor.rowcount)
        columns = tuple(getattr(column, 'name', None) or column[0] for column in cursor.description)
        rows = cursor.fetchall()
        if len(rows) > limit:
            raise CaptureSQLError('leitura_exige_paginacao')
        return Result(tuple(Record(columns, row) for row in rows), rowcount=len(rows))

    def execute(self, sql, params=()):
        if self.closed:
            raise CaptureSQLError('sessao_fechada')
        if ' '.join(sql.split()) not in self.queries:
            raise CaptureSQLError('consulta_nao_catalogada')
        if self.current is not None:
            return self._execute(self.current, sql, tuple(params))
        if not sql.lstrip().startswith('SELECT '):
            raise CaptureSQLError('transacao_necessaria')
        with self.session() as cursor:
            return self._execute(cursor, sql, tuple(params))

    def executemany(self, sql, rows):
        if self.current is None:
            raise CaptureSQLError('transacao_necessaria')
        changed = 0
        for number, values in enumerate(rows):
            if number >= self.batch_limit:
                raise CaptureSQLError('lote_excessivo')
            changed += self.execute(sql, values).rowcount
        return Result(rowcount=changed)

    def close(self):
        if self.current is not None:
            raise CaptureSQLError('transacao_em_andamento')
        self.closed = True


class PostgresIntegratedEffects(IntegratedEffects):
    def __init__(self, database, connection_factory, *, scope=None):
        if not isinstance(database, str) or DATABASE.fullmatch(database) is None:
            raise CaptureSQLError('destino_divergente')
        self.scope = scope
        self._connection = EffectSQLPort(PostgresCaptureJournal(database, connection_factory))

    @contextmanager
    def _transaction(self):
        with self._connection.transaction():
            yield
            self._commit()

    def _commit(self):
        # The enclosing SQL connection commits after this failure-injection hook.
        pass

    def initialize_synthetic(self):
        with self._connection.session(write=True, initialized=False) as cursor:
            cursor.execute('SELECT 1 FROM ' + CONTROL + " WHERE store_kind='effects'")
            if cursor.fetchone() is not None:
                raise CaptureSQLError('destino_nao_vazio')
            for name in STORES['effects']['tables']:
                cursor.execute('SELECT 1 FROM operacional.alertad_v2_effects_' + name + ' LIMIT 1')
                if cursor.fetchone() is not None:
                    raise CaptureSQLError('destino_nao_vazio')
            cursor.execute('INSERT INTO ' + CONTROL + ' VALUES (%s,%s,%s,%s)', ('effects', 1094993202, 2, 0))
            for name in STORES['effects']['tables']:
                cursor.execute('INSERT INTO ' + TABLE_CONTROL + ' VALUES (%s,%s,%s)', ('effects', name, 0))
