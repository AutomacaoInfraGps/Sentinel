from contextlib import closing
from datetime import timedelta
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from alertad_v2.capture import BatchCollector, SourceContractError, SourceUnavailable
from alertad_v2.contracts import CaptureBatch, Cursor, Envelope, Lane, SourcePage
from alertad_v2.journal import SqliteCaptureJournal
from alertad_v2.scheduling import PrioritizedReader
from tests.test_capture_journal import event, batch, NOW


class FakeSource:
    def __init__(self, events, *, page_size=31):
        self.events = tuple(events)
        self.page_size = page_size
        self.calls = 0

    def read_after(self, cursor, *, max_events, max_bytes):
        self.calls += 1
        offset = cursor.sequence if cursor else 0
        rows = []
        size = 0
        for item in self.events[offset:offset + min(max_events, self.page_size)]:
            if size + item.byte_size > max_bytes:
                break
            rows.append(item)
            size += item.byte_size
        end = offset + len(rows)
        next_cursor = Cursor('position-' + str(end), 'generation-a', end) if rows else cursor
        return SourcePage(tuple(rows), next_cursor, end < len(self.events))


class CollectionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.journal = SqliteCaptureJournal(Path(self.temp.name) / 'v2.db')

    def tearDown(self):
        self.journal.close()
        self.temp.cleanup()

    def collector(self, source, **kwargs):
        return BatchCollector(self.journal, source, source_name='fake-source', lane=Lane.RECENT, **kwargs)

    def test_native_pages_are_combined_into_one_atomic_capture(self):
        source = FakeSource(event(i) for i in range(500))
        collector = self.collector(source, max_seconds=5)
        with patch.object(self.journal, '_commit', wraps=self.journal._commit) as commit:
            result = collector.collect_once()
        self.assertEqual(result.receipt.inserted, 500)
        self.assertEqual(source.calls, 17)
        self.assertEqual(commit.call_count, 1)
        self.assertEqual(result.receipt.cursor.sequence, 500)

    def test_byte_limit_flushes_without_skipping_next_page(self):
        source = FakeSource(event(i, payload='{"data":"' + 'x' * 40000 + '"}') for i in range(5))
        collector = self.collector(source, max_bytes=65536)
        for _ in range(5):
            self.assertEqual(collector.collect_once().receipt.inserted, 1)
        self.assertEqual(self.journal.checkpoint('fake-source', Lane.RECENT).sequence, 5)

    def test_time_budget_is_checked_between_native_pages(self):
        ticks = [0.0]
        source = FakeSource(event(i) for i in range(100))
        original = source.read_after
        def read(*args, **kwargs):
            result = original(*args, **kwargs)
            ticks[0] += 0.2
            return result
        source.read_after = read
        collector = self.collector(source, max_seconds=0.25, clock=lambda: ticks[0])
        self.assertEqual(collector.collect_once().receipt.inserted, 62)
        self.assertEqual(source.calls, 2)

    def test_source_failure_preserves_captured_prefix(self):
        source = FakeSource(event(i) for i in range(100))
        original = source.read_after
        def read(cursor, **kwargs):
            if cursor is not None:
                raise SourceUnavailable('private source details')
            return original(cursor, **kwargs)
        source.read_after = read
        result = self.collector(source).collect_once()
        self.assertEqual(result.receipt.inserted, 31)
        self.assertEqual(result.source_error, 'SourceUnavailable')
        self.assertEqual(self.journal.checkpoint('fake-source', Lane.RECENT).sequence, 31)

    def test_busy_retries_buffered_batch_without_reading_more_from_source(self):
        source = FakeSource(event(i) for i in range(20))
        collector = self.collector(source)
        with closing(sqlite3.connect(self.journal.path)) as reader:
            reader.execute('BEGIN')
            reader.execute('SELECT * FROM queue_counters').fetchall()
            self.assertEqual(collector.collect_once().status, 'database_busy')
            self.assertIsNone(self.journal.checkpoint('fake-source', Lane.RECENT))
            reader.rollback()
        result = collector.collect_once()
        self.assertEqual(result.receipt.inserted, 20)
        self.assertEqual(source.calls, 1)

    def test_other_database_errors_are_propagated(self):
        source = FakeSource([event(1)])
        with patch.object(self.journal, 'append', side_effect=sqlite3.OperationalError('readonly')):
            with self.assertRaises(sqlite3.OperationalError):
                self.collector(source).collect_once()

    def test_empty_source_does_not_write_or_advance_checkpoint(self):
        with patch.object(self.journal, '_commit', wraps=self.journal._commit) as commit:
            self.assertEqual(self.collector(FakeSource([])).collect_once().status, 'idle')
        self.assertEqual(commit.call_count, 0)
        self.assertIsNone(self.journal.checkpoint('fake-source', Lane.RECENT))

    def test_invalid_source_cursor_does_not_move_durable_position(self):
        class BadSource:
            def read_after(self, cursor, **kwargs):
                return SourcePage((event(1),), Cursor('skip', 'generation-a', 50), False)
        with self.assertRaises(SourceContractError):
            self.collector(BadSource()).collect_once()
        self.assertIsNone(self.journal.checkpoint('fake-source', Lane.RECENT))

    def test_recent_is_selected_before_24_hour_backlog_without_erasing_history(self):
        cursor = None
        for offset in range(0, 20000, 500):
            items = tuple(event(i, at=NOW - timedelta(hours=24)) for i in range(offset, offset + 500))
            next_cursor = Cursor('old-' + str(offset + 500), 'history', offset + 500)
            self.journal.append(CaptureBatch('fake-source', Lane.RECOVERY, cursor, next_cursor, items))
            cursor = next_cursor
        self.journal.append(batch([99999]))
        picked = PrioritizedReader(self.journal).next_batch(limit=1)
        self.assertEqual(picked[0].envelope.event_key, 'synthetic-99999')
        self.assertEqual(self.journal.pending_counts()[Lane.RECOVERY], 20000)

    def test_recovery_is_not_starved_by_recent_work(self):
        self.journal.append(batch(range(8)))
        self.journal.append(batch([90, 91], lane=Lane.RECOVERY))
        reader = PrioritizedReader(self.journal, recent_weight=2)
        lanes = []
        for _ in range(3):
            rows = reader.next_batch(limit=1)
            lanes.append(rows[0].lane)
            self.journal.acknowledge_processed([row.envelope.event_key for row in rows])
        self.assertEqual(lanes, [Lane.RECENT, Lane.RECENT, Lane.RECOVERY])
