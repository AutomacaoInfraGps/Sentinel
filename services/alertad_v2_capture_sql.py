"""Capture journal SQL contract, restricted to a dedicated synthetic V2 isolate.

No production selector, worker, AD adapter or SQLite connection is opened here.
"""
from contextlib import contextmanager
from datetime import datetime, timezone
import re

from services.alertad_v2.src.alertad_v2.contracts import (
    CaptureBatch, CaptureBusy, CaptureReceipt, Cursor, Envelope, Lane, MAX_BATCH_EVENTS,
    MAX_EVENT_BYTES, PendingEvent, nonempty, ScopeAccessError,
)
from services.alertad_v2.src.alertad_v2.journal import CheckpointConflict, EvidenceConflict
from services.alertad_v2_schema import STORES


DATABASE = re.compile(r'sentinel_alertad_v2_(?:core|recovery|effects|directory|publication|runtime|web)_[0-9]{8}_[0-9]{6}_[0-9]{3}')
LOCK_SQL = 'SELECT pg_catalog.pg_advisory_xact_lock(1094997554,3)'
EFFECTS_LOCK_SQL = 'SELECT pg_catalog.pg_advisory_xact_lock(1094993202,2)'
DIRECTORY_LOCK_SQL = 'SELECT pg_catalog.pg_advisory_xact_lock(1094997042,2)'
COMMANDS_LOCK_SQL = 'SELECT pg_catalog.pg_advisory_xact_lock(1094992690,1)'
PUBLICATION_LOCK_SQL = 'SELECT pg_catalog.pg_advisory_xact_lock(1094996018,1)'
RUNTIME_HEALTH_LOCK_SQL = 'SELECT pg_catalog.pg_advisory_xact_lock(1094996018,2)'
DIRECTORY_HEALTH_LOCK_SQL = 'SELECT pg_catalog.pg_advisory_xact_lock(1094996018,3)'
RESOURCE_LOCKS = {'capture': LOCK_SQL, 'effects': EFFECTS_LOCK_SQL,
                  'directory': DIRECTORY_LOCK_SQL, 'commands': COMMANDS_LOCK_SQL, 'publication': PUBLICATION_LOCK_SQL,
                  'health_runtime': RUNTIME_HEALTH_LOCK_SQL, 'health_directory': DIRECTORY_HEALTH_LOCK_SQL}
CONTROL = 'operacional.alertad_v2_source_control'
TABLE_CONTROL = 'operacional.alertad_v2_table_control'
MAX_INTEGER = 2**63 - 1


class CaptureSQLError(RuntimeError):
    def __init__(self, code='indisponivel', *, sqlstate=None):
        self.code = code
        self.sqlstate = sqlstate if isinstance(sqlstate, str) and re.fullmatch(r'[0-9A-Z]{5}', sqlstate) else None
        super().__init__('Captura SQL V2 nao confirmada (' + code + ').')


class CaptureSQLBusy(CaptureSQLError, CaptureBusy):
    pass


def table(name):
    if name not in STORES['capture']['tables']:
        raise CaptureSQLError('tabela_divergente')
    return 'operacional.alertad_v2_capture_' + name


def marks(keys):
    return ','.join('%s' for _ in keys)


class PostgresCaptureJournal:
    def __init__(self, database, connection_factory):
        if not isinstance(database, str) or DATABASE.fullmatch(database) is None:
            raise CaptureSQLError('destino_divergente')
        self.database, self.factory = database, connection_factory

    @contextmanager
    def _cursor(self, *, write=False, require_initialized=True, budget_ms=5000, lock_ms=100, resource='capture'):
        if resource not in RESOURCE_LOCKS:
            raise ValueError('invalid SQL resource')
        if type(budget_ms) is not int or not 1 <= budget_ms <= 5000:
            raise ValueError('invalid SQL budget')
        if type(lock_ms) is not int or not 1 <= lock_ms <= 100:
            raise ValueError('invalid lock budget')
        completed = False
        try:
            with self.factory() as connection:
                if write and self.database.startswith(('sentinel_alertad_v2_runtime_', 'sentinel_alertad_v2_web_')) and getattr(connection, 'worker_fenced', False) is not True:
                    raise CaptureSQLError('worker_lock_ausente')
                with connection.cursor() as cursor:
                    cursor.execute('SET TRANSACTION ISOLATION LEVEL READ COMMITTED' if write else
                                   'SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
                    cursor.execute("SET LOCAL statement_timeout='" + str(budget_ms) + "ms'")
                    cursor.execute("SET LOCAL lock_timeout='" + str(lock_ms) + "ms'")
                    cursor.execute('SELECT current_database(),current_user,inet_server_port()')
                    if cursor.fetchone() != (self.database, 'sentinel_collector', 5433):
                        raise CaptureSQLError('destino_divergente')
                    if write:
                        cursor.execute(RESOURCE_LOCKS[resource])
                    if require_initialized:
                        cursor.execute('SELECT application_id,schema_version FROM ' + CONTROL + " WHERE store_kind='capture'")
                        if cursor.fetchone() != (1094997554, 3):
                            raise CaptureSQLError('captura_nao_inicializada')
                    yield cursor
                completed = True
        except (CaptureSQLError, CheckpointConflict, EvidenceConflict, ValueError, ScopeAccessError):
            raise
        except Exception as error:
            sqlstate = getattr(error, 'sqlstate', None)
            if write and completed:
                raise CaptureSQLError('commit_incerto', sqlstate=sqlstate) from None
            if sqlstate in {'55P03', '40P01', '40001'}:
                raise CaptureSQLBusy('ocupado', sqlstate=sqlstate) from None
            if sqlstate == '57014':
                raise CaptureSQLBusy('orcamento', sqlstate=sqlstate) from None
            raise CaptureSQLError(sqlstate=sqlstate) from None

    def initialize_synthetic(self):
        """Initialize only empty capture tables; never repair or reload an authority."""
        with self._cursor(write=True, require_initialized=False) as cursor:
            cursor.execute('SELECT 1 FROM ' + CONTROL + " WHERE store_kind='capture'")
            if cursor.fetchone() is not None:
                raise CaptureSQLError('destino_nao_vazio')
            for name in STORES['capture']['tables']:
                cursor.execute('SELECT 1 FROM ' + table(name) + ' LIMIT 1')
                if cursor.fetchone() is not None:
                    raise CaptureSQLError('destino_nao_vazio')
            cursor.execute('INSERT INTO ' + CONTROL + ' VALUES (%s,%s,%s,%s)', ('capture', 1094997554, 3, 0))
            for name in STORES['capture']['tables']:
                cursor.execute('INSERT INTO ' + TABLE_CONTROL + ' VALUES (%s,%s,%s)', ('capture', name, 0))
            for lane in Lane:
                order = self._allocate(cursor, 'queue_counters')
                cursor.execute('INSERT INTO ' + table('queue_counters') + ' VALUES (%s,%s,0)', (order, str(lane)))

    def _allocate(self, cursor, name):
        table(name)
        cursor.execute('UPDATE ' + TABLE_CONTROL + ' SET source_highwater=source_highwater+1 '
                       'WHERE store_kind=%s AND table_name=%s AND source_highwater<%s RETURNING source_highwater',
                       ('capture', name, MAX_INTEGER))
        row = cursor.fetchone()
        if row is None:
            raise CaptureSQLError('contador_nao_confirmado')
        return row[0]

    def _checkpoint(self, cursor, source, lane):
        cursor.execute('SELECT position,generation,sequence FROM ' + table('capture_checkpoints') +
                       ' WHERE source=%s AND lane=%s', (source, str(lane)))
        row = cursor.fetchone()
        return Cursor(*row) if row is not None else None

    def _change_count(self, cursor, lane, delta):
        cursor.execute('UPDATE ' + table('queue_counters') + ' SET pending=pending+%s WHERE lane=%s', (delta, str(lane)))
        if cursor.rowcount != 1:
            raise CaptureSQLError('contador_nao_confirmado')

    def checkpoint(self, source, lane):
        nonempty(source, 'source')
        lane = Lane(lane)
        with self._cursor() as cursor:
            return self._checkpoint(cursor, source, lane)

    def _save_checkpoint(self, cursor, batch, current, stamp):
        values = (batch.next_cursor.position, batch.next_cursor.generation,
                  batch.next_cursor.sequence, stamp, batch.digest, batch.source, str(batch.lane))
        if current is not None:
            cursor.execute('UPDATE ' + table('capture_checkpoints') +
                           ' SET position=%s,generation=%s,sequence=%s,updated_at_utc=%s,batch_digest=%s '
                           'WHERE source=%s AND lane=%s', values)
        else:
            order = self._allocate(cursor, 'capture_checkpoints')
            cursor.execute('INSERT INTO ' + table('capture_checkpoints') +
                           ' (source_order,position,generation,sequence,updated_at_utc,batch_digest,source,lane) '
                           'VALUES (%s,%s,%s,%s,%s,%s,%s,%s)', (order, *values))

    def append(self, batch):
        if not isinstance(batch, CaptureBatch):
            raise ValueError('explicit capture batch required')
        evidence = {}
        for event in batch.events:
            if event.event_key in evidence and evidence[event.event_key] != event.digest:
                raise EvidenceConflict('event identity has conflicting evidence')
            evidence[event.event_key] = event.digest
        keys = tuple(evidence)
        stamp = datetime.now(timezone.utc).isoformat()
        with self._cursor(write=True) as cursor:
            current = self._checkpoint(cursor, batch.source, batch.lane)
            cursor.execute('SELECT event_key,digest FROM ' + table('capture_events') +
                           ' WHERE event_key IN (' + marks(keys) + ')', keys)
            existing = dict(cursor.fetchall())
            if any(existing[key] != evidence[key] for key in existing):
                raise EvidenceConflict('event identity has conflicting evidence')
            if current != batch.expected:
                cursor.execute('SELECT batch_digest FROM ' + table('capture_checkpoints') +
                               ' WHERE source=%s AND lane=%s', (batch.source, str(batch.lane)))
                saved = cursor.fetchone()
                if current == batch.next_cursor and len(existing) == len(keys) and saved and saved[0] == batch.digest:
                    return CaptureReceipt(0, len(batch.events), current, True)
                raise CheckpointConflict('capture position changed; batch not confirmed')
            inserted = 0
            # SQLite AUTOINCREMENT consumes a position even for an ignored duplicate.
            for event in batch.events:
                cursor.execute('UPDATE ' + CONTROL + ' SET autoincrement_highwater=autoincrement_highwater+1 '
                               'WHERE store_kind=%s AND autoincrement_highwater<%s RETURNING autoincrement_highwater',
                               ('capture', MAX_INTEGER))
                row = cursor.fetchone()
                if row is None:
                    raise CaptureSQLError('contador_nao_confirmado')
                ingress = row[0]
                cursor.execute('INSERT INTO ' + table('capture_events') +
                               ' (source_order,ingress_id,event_key,occurred_at_utc,payload_json,digest,captured_at_utc) '
                               'VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(event_key) DO NOTHING',
                               (ingress, ingress, event.event_key, event.occurred_at.isoformat(),
                                event.payload_json, event.digest, stamp))
                inserted += cursor.rowcount
                if cursor.rowcount:
                    cursor.execute('UPDATE ' + TABLE_CONTROL + ' SET source_highwater=%s '
                                   'WHERE store_kind=%s AND table_name=%s AND source_highwater<%s',
                                   (ingress, 'capture', 'capture_events', ingress))
            queued = 0
            for key in keys:
                cursor.execute('SELECT 1 FROM ' + table('work_items') + ' WHERE event_key=%s', (key,))
                if cursor.fetchone() is not None:
                    continue
                order = self._allocate(cursor, 'work_items')
                cursor.execute('INSERT INTO ' + table('work_items') + ' (source_order,event_key,ingress_id,lane,done) '
                               'SELECT %s,event_key,ingress_id,%s,0 FROM ' + table('capture_events') + ' WHERE event_key=%s',
                               (order, str(batch.lane), key))
                queued += cursor.rowcount
            self._change_count(cursor, batch.lane, queued)
            if batch.lane is Lane.RECENT:
                cursor.execute('UPDATE ' + table('work_items') + " SET lane='recent' WHERE lane='recovery' AND done=0 "
                               'AND event_key IN (' + marks(keys) + ')', keys)
                promoted = cursor.rowcount
                self._change_count(cursor, Lane.RECOVERY, -promoted)
                self._change_count(cursor, Lane.RECENT, promoted)
            self._save_checkpoint(cursor, batch, current, stamp)
        return CaptureReceipt(inserted, len(batch.events) - inserted, batch.next_cursor)

    def pending_counts(self):
        with self._cursor() as cursor:
            cursor.execute('SELECT lane,pending FROM ' + table('queue_counters'))
            return {Lane(row[0]): row[1] for row in cursor.fetchall()}

    def pending(self, lane, *, limit=MAX_BATCH_EVENTS, max_bytes=1_048_576):
        if type(limit) is not int or not 1 <= limit <= MAX_BATCH_EVENTS:
            raise ValueError('invalid pending limit')
        if type(max_bytes) is not int or max_bytes < MAX_EVENT_BYTES:
            raise ValueError('pending byte budget must fit one event')
        lane = Lane(lane)
        with self._cursor() as cursor:
            cursor.execute('SELECT e.event_key,e.occurred_at_utc,e.payload_json,e.captured_at_utc FROM ' + table('work_items') +
                           ' w JOIN ' + table('capture_events') + ' e ON e.event_key=w.event_key '
                           'WHERE w.lane=%s AND w.done=0 ORDER BY w.ingress_id LIMIT %s', (str(lane), limit))
            result, size = [], 0
            for row in cursor:
                event = Envelope(row[0], datetime.fromisoformat(row[1]), row[2])
                if size + event.byte_size > max_bytes:
                    break
                result.append(PendingEvent(event, lane, datetime.fromisoformat(row[3])))
                size += event.byte_size
            return tuple(result)

    def acknowledge_processed(self, event_keys):
        keys = []
        # Bound the input iterator itself, including duplicates.
        for number, key in enumerate(event_keys):
            if number >= MAX_BATCH_EVENTS:
                raise ValueError('acknowledgement must be bounded')
            nonempty(key, 'event_key', 256)
            if key not in keys:
                keys.append(key)
        if not keys:
            raise ValueError('acknowledgement must be bounded')
        with self._cursor(write=True) as cursor:
            cursor.execute('SELECT lane,done FROM ' + table('work_items') + ' WHERE event_key IN (' + marks(keys) + ')', tuple(keys))
            rows = cursor.fetchall()
            if len(rows) != len(keys):
                raise ValueError('acknowledgement contains unknown events')
            cursor.execute('UPDATE ' + table('work_items') + ' SET done=1 WHERE event_key IN (' + marks(keys) + ')', tuple(keys))
            for lane in Lane:
                amount = sum(row[0] == lane and not row[1] for row in rows)
                self._change_count(cursor, lane, -amount)
