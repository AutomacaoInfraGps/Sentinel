from datetime import datetime, timedelta, timezone
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest

from alertad_v2.contracts import CaptureBatch, Cursor, Envelope, Lane
from alertad_v2.journal import SqliteCaptureJournal, CheckpointConflict, EvidenceConflict, ForeignDatabase


NOW = datetime(2026, 12, 3, 12, tzinfo=timezone.utc)


def event(number, *, at=NOW, payload=None):
    return Envelope('synthetic-' + str(number), at, payload or '{"kind":"synthetic"}')


def batch(numbers, *, expected=None, lane=Lane.RECENT):
    events = tuple(event(number) for number in numbers)
    sequence = (expected.sequence if expected else 0) + len(events)
    return CaptureBatch('fake-source', lane, expected, Cursor('position-' + str(sequence), 'generation-a', sequence), events)


class JournalTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / 'v2.db'
        self.journal = SqliteCaptureJournal(self.path)

    def tearDown(self):
        self.journal.close()
        self.temp.cleanup()

    def test_batch_and_cursor_are_confirmed_together(self):
        item = batch(range(100))
        receipt = self.journal.append(item)
        self.assertEqual(receipt.inserted, 100)
        self.assertEqual(self.journal.checkpoint('fake-source', Lane.RECENT), item.next_cursor)
        self.assertEqual(self.journal.pending_counts(), {Lane.RECENT: 100, Lane.RECOVERY: 0})
        self.journal.close()
        self.journal = SqliteCaptureJournal(self.path)
        self.assertEqual(len(self.journal.pending(Lane.RECENT)), 100)

    def test_ambiguous_receipt_can_be_replayed_without_duplicate_rows(self):
        item = batch(range(10))
        self.journal.append(item)
        receipt = self.journal.append(item)
        self.assertTrue(receipt.replayed_receipt)
        self.assertEqual(receipt.inserted, 0)
        self.assertEqual(receipt.repeated, 10)
        self.assertEqual(self.journal.pending_counts()[Lane.RECENT], 10)

    def test_stale_cursor_does_not_insert_unconfirmed_events(self):
        first = batch([1])
        self.journal.append(first)
        with self.assertRaises(CheckpointConflict):
            self.journal.append(batch([2]))
        self.assertEqual(self.journal.pending_counts()[Lane.RECENT], 1)

    def test_same_next_cursor_with_different_batch_is_not_a_receipt_replay(self):
        self.journal.append(batch([1, 2]))
        with self.assertRaises(CheckpointConflict):
            self.journal.append(batch([1, 1]))
        self.assertEqual(self.journal.pending_counts()[Lane.RECENT], 2)

    def test_completed_event_is_not_requeued_by_later_lane_overlap(self):
        self.journal.append(batch([1], lane=Lane.RECOVERY))
        self.journal.acknowledge_processed(['synthetic-1'])
        self.journal.append(batch([1]))
        self.assertEqual(self.journal.pending_counts(), {Lane.RECENT: 0, Lane.RECOVERY: 0})

    def test_acknowledgement_with_unknown_key_is_atomic(self):
        self.journal.append(batch([1]))
        with self.assertRaises(ValueError):
            self.journal.acknowledge_processed(['synthetic-1', 'unknown'])
        self.assertEqual(self.journal.pending_counts()[Lane.RECENT], 1)

    def test_evidence_collision_rolls_back_whole_batch(self):
        first = batch([1])
        self.journal.append(first)
        changed = Envelope('synthetic-1', NOW, '{"changed":true}')
        second = CaptureBatch('fake-source', Lane.RECENT, first.next_cursor,
            Cursor('position-3', 'generation-a', 3), (event(2), changed))
        with self.assertRaises(EvidenceConflict):
            self.journal.append(second)
        self.assertEqual(self.journal.checkpoint('fake-source', Lane.RECENT), first.next_cursor)
        self.assertEqual(self.journal.pending_counts()[Lane.RECENT], 1)

    def test_same_evidence_in_two_lanes_is_not_duplicated_and_recent_is_promoted(self):
        self.journal.append(batch([1, 2], lane=Lane.RECOVERY))
        self.journal.append(batch([2, 3]))
        self.assertEqual(self.journal.pending_counts(), {Lane.RECENT: 2, Lane.RECOVERY: 1})
        self.assertEqual([row.envelope.event_key for row in self.journal.pending(Lane.RECENT)], ['synthetic-2', 'synthetic-3'])

    def test_ack_is_idempotent_and_does_not_erase_evidence(self):
        self.journal.append(batch([1, 2]))
        self.journal.acknowledge_processed(['synthetic-1'])
        self.journal.acknowledge_processed(['synthetic-1'])
        self.assertEqual(self.journal.pending_counts()[Lane.RECENT], 1)
        with closing(sqlite3.connect(self.path)) as connection:
            self.assertEqual(connection.execute('SELECT COUNT(*) FROM capture_events').fetchone()[0], 2)

    def test_commit_busy_reverts_events_and_checkpoint_then_allows_retry(self):
        item = batch(range(20))
        reader = sqlite3.connect(self.path)
        reader.execute('BEGIN')
        reader.execute('SELECT * FROM queue_counters').fetchall()
        try:
            with self.assertRaises(sqlite3.OperationalError) as caught:
                self.journal.append(item)
            self.assertEqual(caught.exception.sqlite_errorcode, sqlite3.SQLITE_BUSY)
        finally:
            reader.close()
        self.assertIsNone(self.journal.checkpoint('fake-source', Lane.RECENT))
        self.assertEqual(self.journal.pending_counts()[Lane.RECENT], 0)
        self.assertEqual(self.journal.append(item).inserted, 20)

    def test_legacy_database_is_refused_without_modification(self):
        foreign = Path(self.temp.name) / 'legacy.db'
        with closing(sqlite3.connect(foreign)) as connection:
            connection.execute('CREATE TABLE legacy(value TEXT)')
            connection.execute('PRAGMA user_version=7')
            connection.commit()
        before = foreign.read_bytes()
        with self.assertRaises(ForeignDatabase):
            SqliteCaptureJournal(foreign)
        self.assertEqual(foreign.read_bytes(), before)

    def test_generation_change_and_cursor_skip_are_rejected(self):
        first = batch([1])
        with self.assertRaises(ValueError):
            CaptureBatch('fake-source', Lane.RECENT, first.next_cursor,
                         Cursor('new', 'generation-b', 2), (event(2),))
        with self.assertRaises(ValueError):
            CaptureBatch('fake-source', Lane.RECENT, first.next_cursor,
                         Cursor('new', 'generation-a', 50), (event(2),))

    def test_payload_is_canonical_and_invalid_data_is_rejected(self):
        self.assertEqual(event(1, payload='{"b":2, "a":1}').digest,
                         event(1, payload='{"a":1,"b":2}').digest)
        with self.assertRaises(ValueError):
            Envelope('invalid', NOW.replace(tzinfo=None), '{}')
        with self.assertRaises(ValueError):
            Envelope('invalid', NOW, '{"number":NaN}')


if __name__ == '__main__':
    unittest.main()
