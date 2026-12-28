from contextlib import closing
from pathlib import Path
import re
import sqlite3
import unittest
from unittest.mock import Mock, patch

from scripts.database import rehearse_alertad_v2_capture_core as base
from scripts.database import rehearse_alertad_v2_recovery_retention as proof
from services import alertad_v2_capture_sql as core
from services.alertad_v2_recovery_sql import PostgresRecoveryPersistence
from services.alertad_v2_retention_sql import PostgresRetentionManager
from services.alertad_v2.src.alertad_v2.capture import BatchCollector
from services.alertad_v2.src.alertad_v2.simulated import SimulatedLog
from tests.unit import alertad_v2_capture_core_test as fixtures

DATABASE = 'sentinel_alertad_v2_recovery_20261228_120000_001'


class RecoveryRetentionTests(unittest.TestCase):
    def setUp(self):
        fixtures.CaptureCoreTests.setUp(self)
        self.factory = lambda: fixtures.Connection(self.dest, database=DATABASE)
        self.journal = core.PostgresCaptureJournal(DATABASE, self.factory)
        ddl = (Path(__file__).resolve().parents[2] / 'scripts/database/sql/065_alertad_v2_recovery_retention.sql').read_text(encoding='utf-8')
        with closing(sqlite3.connect(self.dest)) as db:
            db.create_collation('C', lambda a, b: (a > b) - (a < b))
            for name, body in re.findall(r'CREATE TABLE ([\w.]+)\s*\((.*?)\);', ddl, re.S):
                db.execute('CREATE TABLE ' + name.replace('operacional.', '') + ' (' + body + ')')
            db.commit()
        base.exercise(DATABASE, self.factory, check_contention=False)

    def test_native_recovery_retention_scenarios_with_explicit_transport_double(self):
        result = proof.exercise(DATABASE, self.factory, check_contention=False)
        self.assertTrue(result['plano_e_checkpoint_seed_atomicos'])
        self.assertTrue(result['retomada_do_cursor_sql_conferida'])
        self.assertTrue(result['somente_detalhes_auth_antigos_excluidos'])
        self.assertFalse(result['lote_pendente_preservado_apos_disputa'])

    def test_batch_collector_reuses_pending_batch_after_sql_busy_without_reading_source_again(self):
        log = SimulatedLog([proof.event('busy-local')])
        port = log.open_range(generation=log.generation, through=None)
        read = Mock(wraps=port.read_after)
        port.read_after = read
        collector = BatchCollector(self.journal, port, source_name='busy-local', lane=core.Lane.RECENT)
        append = self.journal.append
        with patch.object(self.journal, 'append', side_effect=core.CaptureSQLBusy('ocupado')):
            self.assertEqual(collector.collect_once().status, 'database_busy')
        self.assertEqual(collector.collect_once().status, 'captured')
        self.assertEqual(read.call_count, 1)

    def test_persistence_rejects_writes_without_transaction_and_nested_transactions(self):
        persistence = PostgresRecoveryPersistence(self.journal)
        with self.assertRaises(core.CaptureSQLError):
            persistence.status('missing', 'complete')
        with persistence.transaction():
            with self.assertRaises(core.CaptureSQLError):
                with persistence.transaction():
                    pass

    def test_low_reserve_and_invalid_time_do_not_open_sql_or_advance_progress(self):
        manager = PostgresRetentionManager(self.journal)
        with patch.object(self.journal, 'factory', side_effect=AssertionError('no SQL without reserve')):
            self.assertEqual(manager.step(now=proof.NOW, free_bytes=0)['status'], 'insufficient_reserve')
            with self.assertRaises(ValueError):
                manager.step(now=proof.NOW.replace(tzinfo=None), free_bytes=1024**3, force=True)

    def test_sql_unavailability_cannot_report_success_or_create_a_local_fallback(self):
        manager = PostgresRetentionManager(self.journal)
        before = set(self.root.iterdir())
        with patch.object(self.journal, 'factory', side_effect=RuntimeError('private error')):
            self.assertEqual(manager.step(now=proof.NOW, free_bytes=1024**3)['status'], 'failed')
        self.assertEqual(set(self.root.iterdir()), before)
        self.assertNotIn('private', str(manager.health()))

    def test_retention_sql_grants_only_payload_update_and_auth_details_delete_in_isolate(self):
        root = Path(__file__).resolve().parents[2]
        ddl = (root / 'scripts/database/sql/065_alertad_v2_recovery_retention.sql').read_text(encoding='utf-8')
        self.assertIn("current_database() !~ '^sentinel_alertad_v2_recovery_", ddl)
        self.assertIn('GRANT UPDATE(payload_json)', ddl)
        self.assertIn('GRANT DELETE ON operacional.alertad_v2_effects_event_details', ddl)
        self.assertNotIn('GRANT DELETE ON operacional.alertad_v2_effects_processed', ddl)


if __name__ == '__main__':
    unittest.main()
