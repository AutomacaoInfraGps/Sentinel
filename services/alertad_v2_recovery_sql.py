"""SQL persistence for the unchanged recovery algorithm; isolated V2 only."""
from contextlib import contextmanager
from datetime import datetime, timezone

from services.alertad_v2_capture_sql import CaptureSQLError, Lane, MAX_INTEGER, table


STREAM_FIELDS = ('stream_id', 'source', 'lane', 'lower_position', 'upper_position',
                 'generation', 'status', 'ordinal', 'first_position')


class PostgresRecoveryPersistence:
    def __init__(self, journal):
        self.journal = journal
        self.current = None

    @contextmanager
    def transaction(self):
        if self.current is not None:
            raise CaptureSQLError('transacao_aninhada')
        with self.journal._cursor(write=True) as cursor:
            self.current = cursor
            try:
                yield
            finally:
                self.current = None

    @contextmanager
    def _read(self):
        if self.current is not None:
            yield self.current
        else:
            with self.journal._cursor() as cursor:
                yield cursor

    def _write(self):
        if self.current is None:
            raise CaptureSQLError('transacao_necessaria')
        return self.current

    def streams(self, source, *, active_only=False):
        with self._read() as cursor:
            sql = 'SELECT ' + ','.join(STREAM_FIELDS) + ' FROM ' + table('capture_streams') + ' WHERE source=%s'
            if active_only:
                sql += " AND status='active'"
            cursor.execute(sql + ' ORDER BY ordinal', (source,))
            return tuple(dict(zip(STREAM_FIELDS, row)) for row in cursor.fetchall())

    def checkpoint(self, key, lane):
        with self._read() as cursor:
            return self.journal._checkpoint(cursor, key, Lane(lane))

    def status(self, key, value):
        if value not in {'active', 'complete', 'gap', 'gap_recovering', 'gap_rebased'}:
            raise ValueError('invalid stream state')
        cursor = self._write()
        cursor.execute('UPDATE ' + table('capture_streams') + ' SET status=%s WHERE stream_id=%s', (value, key))
        if cursor.rowcount != 1:
            raise CaptureSQLError('stream_nao_confirmado')

    def gap(self, source, stream, reason):
        cursor = self._write()
        self.status(stream['stream_id'], 'gap')
        cursor.execute('SELECT 1 FROM ' + table('coverage_gaps') + ' WHERE stream_id=%s', (stream['stream_id'],))
        if cursor.fetchone() is not None:
            return
        order = self.journal._allocate(cursor, 'coverage_gaps')
        cursor.execute('INSERT INTO ' + table('coverage_gaps') + ' VALUES (%s,%s,%s,%s,%s,%s)',
                       (order, order, source, stream['stream_id'], reason, datetime.now(timezone.utc).isoformat()))

    def add(self, key, source, lane, lower, upper, generation, first):
        cursor = self._write()
        cursor.execute('SELECT COALESCE(MAX(ordinal),0)+1 FROM ' + table('capture_streams'))
        ordinal = cursor.fetchone()[0]
        if not 1 <= ordinal <= MAX_INTEGER:
            raise CaptureSQLError('contador_nao_confirmado')
        order = self.journal._allocate(cursor, 'capture_streams')
        cursor.execute('INSERT INTO ' + table('capture_streams') + ' (source_order,' + ','.join(STREAM_FIELDS) +
                       ') VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)',
                       (order, key, source, str(lane), lower, upper, generation, 'active', ordinal, first))
        if lower is not None:
            order = self.journal._allocate(cursor, 'capture_checkpoints')
            cursor.execute('INSERT INTO ' + table('capture_checkpoints') + ' VALUES (%s,%s,%s,%s,%s,%s,%s,%s)',
                           (order, key, str(lane), lower, generation, 0,
                            datetime.now(timezone.utc).isoformat(), 'split-seed'))

    def demote(self, key, upper):
        cursor = self._write()
        cursor.execute('UPDATE ' + table('capture_streams') + " SET lane='recovery',upper_position=%s WHERE stream_id=%s", (upper, key))
        cursor.execute('UPDATE ' + table('capture_checkpoints') + " SET lane='recovery' WHERE source=%s AND lane='recent'", (key,))

    def gap_count(self, source):
        with self._read() as cursor:
            cursor.execute('SELECT count(*) FROM ' + table('coverage_gaps') + ' WHERE source=%s', (source,))
            return cursor.fetchone()[0]
