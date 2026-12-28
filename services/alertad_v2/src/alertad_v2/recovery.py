"""Durable split ranges. All native source operations belong behind the source port."""
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Protocol
from uuid import uuid4

from .capture import BatchCollector, CaptureStep, SourceUnavailable
from .contracts import Cursor, Lane, Source, nonempty


class CoverageGap(SourceUnavailable):
    """A retained source position cannot be read; never treat as an empty range."""
    REASONS = {
        'source generation changed': 'generation_changed',
        'generation changed': 'generation_changed',
        'generation changed during snapshot': 'generation_changed',
        'bookmark_not_retained': 'cursor_not_retained',
        'bookmark_evicted_during_seek': 'cursor_not_retained',
        'position no longer retained': 'cursor_not_retained',
        'upper_bookmark_not_retained': 'upper_not_retained',
        'first retained position changed': 'head_not_retained',
        'range ended before upper bookmark': 'upper_not_reached',
    }

    def __init__(self, reason='position_not_retained'):
        self.reason_code = reason if reason in self.REASONS.values() else self.REASONS.get(reason, 'position_not_retained')
        super().__init__(self.reason_code)


@dataclass(frozen=True)
class SourceSnapshot:
    generation: str
    tail: str | None
    head: str | None = None

    def __post_init__(self):
        nonempty(self.generation, 'generation')
        if self.tail is not None:
            nonempty(self.tail, 'tail', 65536)
        if self.head is not None:
            nonempty(self.head, 'head', 65536)


class RangedLog(Protocol):
    def snapshot(self) -> SourceSnapshot: ...
    def open_range(self, *, generation: str, through: str | None, first: str | None = None) -> Source: ...


class SqliteRecoveryPersistence:
    """Existing SQLite statements, kept behind the recovery persistence port."""
    def __init__(self, journal):
        self.journal = journal

    def transaction(self):
        return self.journal._transaction()

    def streams(self, source, *, active_only=False):
        sql = 'SELECT * FROM capture_streams WHERE source=?'
        if active_only:
            sql += " AND status='active'"
        return tuple(dict(row) for row in self.journal._connection.execute(sql + ' ORDER BY ordinal', (source,)))

    def checkpoint(self, key, lane):
        return self.journal.checkpoint(key, lane)

    def status(self, key, value):
        self.journal._connection.execute('UPDATE capture_streams SET status=? WHERE stream_id=?', (value, key))

    def gap(self, source, stream, reason):
        self.status(stream['stream_id'], 'gap')
        self.journal._connection.execute('INSERT OR IGNORE INTO coverage_gaps(source,stream_id,reason,created_at_utc) VALUES(?,?,?,?)',
            (source, stream['stream_id'], reason, datetime.now(timezone.utc).isoformat()))

    def add(self, key, source, lane, lower, upper, generation, first):
        ordinal = self.journal._one('SELECT COALESCE(MAX(ordinal),0)+1 FROM capture_streams')[0]
        self.journal._connection.execute('INSERT INTO capture_streams VALUES(?,?,?,?,?,?,?,?,?)',
            (key, source, lane, lower, upper, generation, 'active', ordinal, first))
        if lower is not None:
            self.journal._connection.execute('INSERT INTO capture_checkpoints VALUES(?,?,?,?,?,?,?)',
                (key, lane, lower, generation, 0, datetime.now(timezone.utc).isoformat(), 'split-seed'))

    def demote(self, key, upper):
        self.journal._connection.execute("UPDATE capture_streams SET lane='recovery',upper_position=? WHERE stream_id=?", (upper, key))
        self.journal._connection.execute("UPDATE capture_checkpoints SET lane='recovery' WHERE source=? AND lane='recent'", (key,))

    def gap_count(self, source):
        return self.journal._one('SELECT COUNT(*) FROM coverage_gaps WHERE source=?', (source,))[0]


class RecoveryController:
    """Single owner. Each step runs at most one recent and one historical batch.

    Ports must provide bounded/timeout-protected operations. A finite Python
    round alone cannot preempt a stuck native call.
    """
    def __init__(self, journal, source: RangedLog, *, source_name: str, batch_size=500, persistence=None):
        nonempty(source_name, 'source_name')
        self.journal, self.source, self.source_name = journal, source, source_name
        self.batch_size = batch_size
        self.persistence = persistence if persistence is not None else SqliteRecoveryPersistence(journal)
        if type(batch_size) is not int or not 1 <= batch_size <= 500:
            raise ValueError('invalid batch size')
        self._collectors = {}
        self._last_history_ordinal = 0
        self._resumed = False

    def streams(self, *, active_only=False):
        return self.persistence.streams(self.source_name, active_only=active_only)

    def _gap(self, stream, reason):
        self.persistence.gap(self.source_name, stream, reason)

    def _add_stream(self, lane, lower, upper, generation, first=None):
        key = uuid4().hex
        self.persistence.add(key, self.source_name, lane, lower, upper, generation, first)

    def resume(self):
        if self._resumed:
            raise RuntimeError('controller already resumed')
        snapshot = self.source.snapshot()
        with self.persistence.transaction():
            active = self.streams(active_only=True)
            if len(active) >= 64:
                raise RuntimeError('too many recovery ranges; operator review required')
            for stream in active:
                if stream['generation'] != snapshot.generation:
                    self._gap(stream, 'generation_changed')
                elif stream['lane'] == Lane.RECENT:
                    cp = self.persistence.checkpoint(stream['stream_id'], Lane.RECENT)
                    if snapshot.tail is None:
                        if cp is None:
                            self.persistence.status(stream['stream_id'], 'complete')
                        else:
                            self._gap(stream, 'source_became_empty')
                    else:
                        self.persistence.demote(stream['stream_id'], snapshot.tail)
            # First startup, or a different source generation, must retain the
            # entire available pre-pivot range instead of silently jumping tail.
            needs_head_range = not any(row['lane'] == Lane.RECENT and row['generation'] == snapshot.generation for row in active)
            extra = 1 + int(needs_head_range and snapshot.tail is not None)
            if len(self.streams(active_only=True)) + extra > 64:
                raise RuntimeError('too many recovery ranges; operator review required')
            if needs_head_range:
                if snapshot.tail is not None:
                    self._add_stream(Lane.RECOVERY, None, snapshot.tail, snapshot.generation, snapshot.head)
            self._add_stream(Lane.RECENT, snapshot.tail, None, snapshot.generation)
        self._resumed = True

    def _step_stream(self, stream):
        key = stream['stream_id']
        lane = Lane(stream['lane'])
        cp = self.persistence.checkpoint(key, lane)
        if lane is Lane.RECOVERY and cp and cp.position == stream['upper_position']:
            with self.persistence.transaction():
                self.persistence.status(key, 'complete')
            self._collectors.pop(key, None)
            return CaptureStep('complete')
        try:
            if key not in self._collectors:
                port = self.source.open_range(generation=stream['generation'], through=stream['upper_position'], first=stream['first_position'])
                self._collectors[key] = BatchCollector(self.journal, port, source_name=key, lane=lane, max_events=self.batch_size)
            result = self._collectors[key].collect_once()
            if lane is Lane.RECOVERY and result.status == 'idle':
                # An idle bounded range that did not reach its persisted upper
                # bookmark is a gap, never proof of completion.
                raise CoverageGap('range ended before upper bookmark')
            return result
        except CoverageGap as exc:
            with self.persistence.transaction():
                self._gap(stream, exc.reason_code)
            self._collectors.pop(key, None)
            return CaptureStep('coverage_gap')
        except SourceUnavailable:
            return CaptureStep('source_unavailable')

    def _salvage_retained_history(self):
        streams = self.streams()
        gaps = [row for row in streams if row['lane'] == Lane.RECOVERY and row['status'] == 'gap']
        if not gaps:
            return
        try:
            snapshot = self.source.snapshot()
        except SourceUnavailable:
            return  # Persisted gap remains eligible for a later bounded retry.
        with self.persistence.transaction():
            active = self.streams(active_only=True)
            existing = any(row['lane'] == Lane.RECOVERY and row['lower_position'] is None
                           and row['first_position'] is None and row['generation'] == snapshot.generation for row in active)
            if snapshot.tail is not None and not existing:
                if len(active) >= 64:
                    raise RuntimeError('too many retained recovery ranges')
                # Loss is already recorded. Start at the retained head at actual
                # read time, rather than demanding an already-evicted head.
                # The upper bookmark remains mandatory; no live unbounded drain.
                self._add_stream(Lane.RECOVERY, None, snapshot.tail, snapshot.generation)
            for row in gaps:
                self.persistence.status(row['stream_id'], 'gap_recovering')

    def _restore_recent_after_gap(self):
        streams = self.streams()
        gaps = [row for row in streams if row['lane'] == Lane.RECENT and row['status'] == 'gap']
        if not gaps:
            return
        try:
            snapshot = self.source.snapshot()
        except SourceUnavailable:
            return
        with self.persistence.transaction():
            extra = 1 + int(snapshot.tail is not None)
            if len(self.streams(active_only=True)) + extra > 64:
                raise RuntimeError('too many recovery ranges for recent restart')
            if snapshot.tail is not None:
                self._add_stream(Lane.RECOVERY, None, snapshot.tail, snapshot.generation)
            self._add_stream(Lane.RECENT, snapshot.tail, None, snapshot.generation)
            for stream in gaps:
                self.persistence.status(stream['stream_id'], 'gap_rebased')

    def step(self, *, recover=True):
        if not self._resumed:
            raise RuntimeError('resume must establish the durable split first')
        active = self.streams(active_only=True)
        recent = next((row for row in active if row['lane'] == Lane.RECENT), None)
        if recent is None:
            self._restore_recent_after_gap()
            active = self.streams(active_only=True)
            recent = next((row for row in active if row['lane'] == Lane.RECENT), None)
        result = {'recent': self._step_stream(recent) if recent else CaptureStep('coverage_gap')}
        if recover:
            self._salvage_retained_history()
            active = self.streams(active_only=True)
        history = [row for row in active if row['lane'] == Lane.RECOVERY]
        if history and recover:
            selected = next((row for row in history if row['ordinal'] > self._last_history_ordinal), history[0])
            self._last_history_ordinal = selected['ordinal']
            result['recovery'] = self._step_stream(selected)
        else:
            result['recovery'] = CaptureStep('idle')
        return result

    def coverage(self):
        streams = self.streams()
        gaps = self.persistence.gap_count(self.source_name)
        recovering = sum(row['lane'] == Lane.RECOVERY and row['status'] == 'active' for row in streams)
        recent = any(row['lane'] == Lane.RECENT and row['status'] == 'active' for row in streams)
        return {'source_contiguous': recent and not recovering and not gaps, 'gaps': gaps, 'recovering_ranges': recovering}
