"""Real child-process crashes against temporary V2 databases only."""
from contextlib import closing
from pathlib import Path
import sqlite3
import subprocess
import sys
import unittest

from alertad_v2.contracts import CaptureBatch, Cursor, Envelope, Lane
from alertad_v2.journal import SqliteCaptureJournal
from tests import test_capture_journal as helpers


class CrashRecoveryTests(unittest.TestCase):
    setUp = helpers.JournalTests.setUp
    tearDown = helpers.JournalTests.tearDown

    def crash(self, *, after_commit):
        self.journal.close()
        source_root = str(Path(__file__).resolve().parents[1] / 'src')
        script = '''
import sys,os
sys.path.insert(0,sys.argv[1])
from datetime import datetime,timezone
from alertad_v2.contracts import CaptureBatch,Cursor,Envelope,Lane
from alertad_v2.journal import SqliteCaptureJournal
journal=SqliteCaptureJournal(sys.argv[2])
journal._connection.execute('PRAGMA cache_size=10')
original_commit=journal._commit
def crash_commit():
    if sys.argv[3]=='after':
        original_commit()
    os._exit(18 if sys.argv[3]=='after' else 17)
journal._commit=crash_commit
events=tuple(Envelope('crash-'+str(i),datetime(2026,12,3,12,tzinfo=timezone.utc),
    '{"data":"'+'x'*16000+'"}') for i in range(100))
journal.append(CaptureBatch('fake-source',Lane.RECENT,None,
    Cursor('position-100','crash-generation',100),events))
raise SystemExit('expected process crash did not happen')
'''
        result = subprocess.run(
            [sys.executable, '-B', '-c', script, source_root, str(self.path), 'after' if after_commit else 'before'],
            capture_output=True, text=True, timeout=15,
        )
        self.assertEqual(result.returncode, 18 if after_commit else 17, result.stderr)
        self.journal = SqliteCaptureJournal(self.path)

    def test_process_dies_before_commit_and_unconfirmed_batch_is_reverted(self):
        self.crash(after_commit=False)
        self.assertIsNone(self.journal.checkpoint('fake-source', Lane.RECENT))
        self.assertEqual(self.journal.pending_counts()[Lane.RECENT], 0)
        with closing(sqlite3.connect(self.path)) as connection:
            self.assertEqual(connection.execute('SELECT COUNT(*) FROM capture_events').fetchone()[0], 0)
            self.assertEqual(connection.execute('PRAGMA quick_check').fetchone()[0], 'ok')

    def test_process_dies_after_commit_and_receipt_replay_does_not_duplicate(self):
        self.crash(after_commit=True)
        cursor = Cursor('position-100', 'crash-generation', 100)
        self.assertEqual(self.journal.checkpoint('fake-source', Lane.RECENT), cursor)
        self.assertEqual(self.journal.pending_counts()[Lane.RECENT], 100)
        events = tuple(Envelope('crash-' + str(i), helpers.NOW, '{"data":"' + 'x' * 16000 + '"}') for i in range(100))
        receipt = self.journal.append(CaptureBatch('fake-source', Lane.RECENT, None, cursor, events))
        self.assertTrue(receipt.replayed_receipt)
        self.assertEqual(self.journal.pending_counts()[Lane.RECENT], 100)
