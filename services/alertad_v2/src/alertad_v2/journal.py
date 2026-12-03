"""Reference durable journal for the isolated V2 bench, not the V1 database."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import sqlite3
from typing import Iterable

from .contracts import (
    CaptureBatch, CaptureReceipt, Cursor, Envelope, Lane, MAX_BATCH_EVENTS,
    MAX_EVENT_BYTES, PendingEvent, nonempty,
)


APPLICATION_ID = 0x41445632
SCHEMA_VERSION = 3


from .database import ForeignDatabase, LocalDatabase


class CheckpointConflict(RuntimeError):
    pass


class EvidenceConflict(RuntimeError):
    pass


class SqliteCaptureJournal(LocalDatabase):
    """One thread owns this connection; consumers are single-owner in this stage.

    Rollback journal + FULL are deliberate bench defaults. No automatic WAL
    switch, legacy migration or assumption of a final production backend.
    """

    application_id = APPLICATION_ID

    def _initialize(self):
        statements = (
            '''CREATE TABLE capture_events(
                ingress_id INTEGER PRIMARY KEY AUTOINCREMENT,
                event_key TEXT NOT NULL UNIQUE, occurred_at_utc TEXT NOT NULL,
                payload_json TEXT NOT NULL, digest TEXT NOT NULL, captured_at_utc TEXT NOT NULL)''',
            '''CREATE TABLE capture_checkpoints(
                source TEXT NOT NULL, lane TEXT NOT NULL CHECK(lane IN ('recent','recovery')),
                position TEXT NOT NULL, generation TEXT NOT NULL, sequence INTEGER NOT NULL,
                updated_at_utc TEXT NOT NULL, batch_digest TEXT NOT NULL, PRIMARY KEY(source,lane))''',
            '''CREATE TABLE work_items(
                event_key TEXT PRIMARY KEY REFERENCES capture_events(event_key),
                ingress_id INTEGER NOT NULL, lane TEXT NOT NULL CHECK(lane IN ('recent','recovery')),
                done INTEGER NOT NULL CHECK(done IN (0,1)))''',
            'CREATE INDEX idx_work_pending ON work_items(lane,done,ingress_id)',
            '''CREATE TABLE queue_counters(lane TEXT PRIMARY KEY, pending INTEGER NOT NULL CHECK(pending>=0))''',
            "INSERT INTO queue_counters VALUES('recent',0),('recovery',0)",
            '''CREATE TABLE capture_streams(stream_id TEXT PRIMARY KEY,source TEXT NOT NULL,
                lane TEXT NOT NULL CHECK(lane IN ('recent','recovery')),lower_position TEXT,
                upper_position TEXT,generation TEXT NOT NULL,status TEXT NOT NULL,
                ordinal INTEGER NOT NULL UNIQUE,first_position TEXT)''',
            '''CREATE TABLE coverage_gaps(gap_id INTEGER PRIMARY KEY,source TEXT NOT NULL,
                stream_id TEXT NOT NULL UNIQUE,reason TEXT NOT NULL,created_at_utc TEXT NOT NULL)''',
        )
        with self._transaction():
            for statement in statements:
                self._connection.execute(statement)
            self._connection.execute('PRAGMA application_id=' + str(APPLICATION_ID))
            self._connection.execute('PRAGMA user_version=' + str(SCHEMA_VERSION))

    def _validate(self):
        if self._one('PRAGMA user_version')[0] != SCHEMA_VERSION:
            raise ForeignDatabase('unsupported V2 journal schema')
        if self._one('PRAGMA journal_mode')[0] != 'delete':
            raise ForeignDatabase('journal mode not supported by this bench backend')
        tables = {row[0] for row in self._connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not {'capture_events', 'capture_checkpoints', 'work_items', 'queue_counters', 'capture_streams', 'coverage_gaps'} <= tables:
            raise ForeignDatabase('incomplete V2 journal')

    def checkpoint(self, source: str, lane: Lane) -> Cursor | None:
        nonempty(source, 'source')
        lane = Lane(lane)
        row = self._one('SELECT position,generation,sequence FROM capture_checkpoints WHERE source=? AND lane=?', (source, lane))
        return Cursor(row[0], row[1], row[2]) if row else None

    def _existing(self, keys):
        placeholders = ','.join('?' for _ in keys)
        cursor = self._connection.execute(
            'SELECT event_key,digest FROM capture_events WHERE event_key IN (' + placeholders + ')', keys)
        try:
            return {row['event_key']: row['digest'] for row in cursor.fetchall()}
        finally:
            cursor.close()

    def append(self, batch: CaptureBatch) -> CaptureReceipt:
        evidence = {}
        for event in batch.events:
            if event.event_key in evidence and evidence[event.event_key] != event.digest:
                raise EvidenceConflict('event identity has conflicting evidence')
            evidence[event.event_key] = event.digest
        keys = tuple(evidence)
        placeholders = ','.join('?' for _ in keys)
        stamp = datetime.now(timezone.utc).isoformat()
        with self._transaction():
            current = self.checkpoint(batch.source, batch.lane)
            existing = self._existing(keys)
            if any(existing[key] != evidence[key] for key in existing):
                raise EvidenceConflict('event identity has conflicting evidence')
            if current != batch.expected:
                saved_digest = self._one('SELECT batch_digest FROM capture_checkpoints WHERE source=? AND lane=?',
                                        (batch.source, batch.lane))
                if current == batch.next_cursor and len(existing) == len(keys) and saved_digest and saved_digest[0] == batch.digest:
                    return CaptureReceipt(0, len(batch.events), current, True)
                raise CheckpointConflict('capture position changed; batch not confirmed')
            inserted = self._connection.executemany('''INSERT OR IGNORE INTO capture_events
                (event_key,occurred_at_utc,payload_json,digest,captured_at_utc) VALUES(?,?,?,?,?)''',
                ((event.event_key, event.occurred_at.isoformat(), event.payload_json, event.digest, stamp)
                 for event in batch.events)).rowcount
            queued = self._connection.execute('''INSERT OR IGNORE INTO work_items(event_key,ingress_id,lane,done)
                SELECT event_key,ingress_id,?,0 FROM capture_events WHERE event_key IN (''' + placeholders + ')',
                (batch.lane, *keys)).rowcount
            self._connection.execute('UPDATE queue_counters SET pending=pending+? WHERE lane=?', (queued, batch.lane))
            if batch.lane is Lane.RECENT:
                promoted = self._connection.execute("UPDATE work_items SET lane='recent' WHERE lane='recovery' AND done=0 AND event_key IN (" + placeholders + ')', keys).rowcount
                self._connection.execute("UPDATE queue_counters SET pending=pending-? WHERE lane='recovery'", (promoted,))
                self._connection.execute("UPDATE queue_counters SET pending=pending+? WHERE lane='recent'", (promoted,))
            self._connection.execute('''INSERT INTO capture_checkpoints VALUES(?,?,?,?,?,?,?)
                ON CONFLICT(source,lane) DO UPDATE SET position=excluded.position,
                    generation=excluded.generation,sequence=excluded.sequence,updated_at_utc=excluded.updated_at_utc,
                    batch_digest=excluded.batch_digest''',
                (batch.source, batch.lane, batch.next_cursor.position, batch.next_cursor.generation, batch.next_cursor.sequence, stamp, batch.digest))
        return CaptureReceipt(inserted, len(batch.events) - inserted, batch.next_cursor)

    def pending_counts(self) -> dict[Lane, int]:
        return {Lane(row[0]): row[1] for row in self._connection.execute('SELECT lane,pending FROM queue_counters').fetchall()}

    def pending(self, lane: Lane, *, limit: int = MAX_BATCH_EVENTS, max_bytes: int = 1_048_576) -> tuple[PendingEvent, ...]:
        if type(limit) is not int or not 1 <= limit <= MAX_BATCH_EVENTS:
            raise ValueError('invalid pending limit')
        if type(max_bytes) is not int or max_bytes < MAX_EVENT_BYTES:
            raise ValueError('pending byte budget must fit one event')
        lane = Lane(lane)
        cursor = self._connection.execute('''SELECT e.event_key,e.occurred_at_utc,e.payload_json,e.captured_at_utc
            FROM work_items w JOIN capture_events e ON e.event_key=w.event_key
            WHERE w.lane=? AND w.done=0 ORDER BY w.ingress_id LIMIT ?''', (lane, limit))
        result = []
        size = 0
        try:
            for row in cursor:
                envelope = Envelope(row[0], datetime.fromisoformat(row[1]), row[2])
                if size + envelope.byte_size > max_bytes:
                    break
                result.append(PendingEvent(envelope, lane, datetime.fromisoformat(row[3])))
                size += envelope.byte_size
        finally:
            cursor.close()
        return tuple(result)

    def acknowledge_processed(self, event_keys: Iterable[str]) -> None:
        """Call only AFTER the application commits idempotent effects. No effects are implemented here."""
        keys = tuple(dict.fromkeys(event_keys))
        if not 1 <= len(keys) <= MAX_BATCH_EVENTS:
            raise ValueError('acknowledgement must be bounded')
        for key in keys:
            nonempty(key, 'event_key', 256)
        placeholders = ','.join('?' for _ in keys)
        with self._transaction():
            rows = self._connection.execute('SELECT lane,done FROM work_items WHERE event_key IN (' + placeholders + ')', keys).fetchall()
            if len(rows) != len(keys):
                raise ValueError('acknowledgement contains unknown events')
            self._connection.execute('UPDATE work_items SET done=1 WHERE event_key IN (' + placeholders + ')', keys)
            for lane in Lane:
                amount = sum(row['lane'] == lane and not row['done'] for row in rows)
                self._connection.execute('UPDATE queue_counters SET pending=pending-? WHERE lane=?', (amount, lane))
