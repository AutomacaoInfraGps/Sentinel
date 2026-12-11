import hashlib
from pathlib import Path
import sqlite3
import tempfile
import unittest

from alertad_v2.contracts import Envelope
from alertad_v2.detection import EffectStore
from alertad_v2.summary import summarize_effects
from tests.test_capture_journal import NOW
from tests.test_detection import auth, pending


class SummaryTests(unittest.TestCase):
    def test_summary_classifies_entries_without_writes_or_account_details(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'effects.db'
            with EffectStore(path) as store:
                store.apply(pending(auth('one'), auth('two'), auth('three'),
                    Envelope('bad', NOW, '{"kind":"invalid"}'),
                    Envelope('skip', NOW, '{"kind":"ignored"}')), now=NOW)
            before = hashlib.sha256(path.read_bytes()).hexdigest()
            result = summarize_effects(path)
            self.assertEqual(result['processed'], {'applied': 3, 'filtered': 1, 'quarantined': 1})
            self.assertEqual(result['alerts'], {'critical': 1})
            self.assertEqual(result['internal_outbox_pending'], 1)
            self.assertNotIn('service-a', str(result))
            self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), before)

    def test_foreign_database_is_refused_without_changes(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'legacy.db'
            connection = sqlite3.connect(path)
            connection.execute('CREATE TABLE legacy(x)')
            connection.close()
            before = path.read_bytes()
            with self.assertRaises(ValueError):
                summarize_effects(path)
            self.assertEqual(path.read_bytes(), before)

    def test_missing_file_is_not_created(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'absent.db'
            with self.assertRaises(FileNotFoundError):
                summarize_effects(path)
            self.assertFalse(path.exists())
