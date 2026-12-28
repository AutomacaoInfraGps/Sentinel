import itertools
from pathlib import Path
import unittest
from unittest.mock import patch

from scripts.database import rehearse_alertad_v2_capture_core as proof
from services import alertad_v2_capture_sql as core
from services.alertad_v2.src.alertad_v2.journal import SqliteCaptureJournal
from tests.unit import alertad_v2_model_test as model_tests


DATABASE = 'sentinel_alertad_v2_core_20261228_120000_001'


class Busy(RuntimeError):
    sqlstate = '55P03'


class Cursor(model_tests.Cursor):
    def execute(self, sql, params=()):
        if sql in (core.LOCK_SQL, core.EFFECTS_LOCK_SQL):
            if self.db.busy:
                raise Busy('private driver detail')
            self.fake = [(None,)]
            return
        super().execute(sql, params)

    def fetchall(self):
        return self.fake if self.fake is not None else self.cursor.fetchall()

    @property
    def rowcount(self):
        return self.cursor.rowcount

    @property
    def description(self):
        return self.cursor.description

    def __iter__(self):
        return iter(self.fake if self.fake is not None else self.cursor)


class Connection(model_tests.Connection):
    def __init__(self, path, *, busy=False, database=DATABASE):
        super().__init__(path, database=database)
        self.busy = busy

    def cursor(self):
        return Cursor(self)

    def __enter__(self):
        return self

    def __exit__(self, kind, value, trace):
        try:
            self.raw.rollback() if kind else self.raw.commit()
        finally:
            self.close()


class CaptureCoreTests(unittest.TestCase):
    def setUp(self):
        # Explicit SQLite transport double, not a PostgreSQL interoperability proof.
        model_tests.V2ModelTests.setUp(self)
        self.factory = lambda: Connection(self.dest)
        self.journal = core.PostgresCaptureJournal(DATABASE, self.factory)

    def test_native_rehearsal_business_flow_through_local_transport_double(self):
        result = proof.exercise(DATABASE, self.factory, check_contention=False)
        self.assertTrue(result['eventos_checkpoint_e_contadores_atomicos'])
        self.assertTrue(result['commit_incerto_resolvido_por_replay_sem_duplicar'])
        self.assertFalse(result['disputa_entre_conexoes_conferida'])

    def test_reference_sqlite_and_sql_backend_match_receipts_lanes_and_highwaters(self):
        self.journal.initialize_synthetic()
        with SqliteCaptureJournal(self.root / 'reference.db') as reference:
            for item in (proof.batch([1, 1, 2], lane=core.Lane.RECOVERY), proof.batch([2, 3])):
                self.assertEqual(reference.append(item), self.journal.append(item))
                self.assertEqual(reference.append(item), self.journal.append(item))
                self.assertEqual(reference.pending_counts(), self.journal.pending_counts())
                self.assertEqual(reference.checkpoint(item.source, item.lane), self.journal.checkpoint(item.source, item.lane))
                for lane in core.Lane:
                    self.assertEqual([(p.envelope, p.lane) for p in reference.pending(lane)],
                                     [(p.envelope, p.lane) for p in self.journal.pending(lane)])
            self.assertEqual(reference._one("SELECT seq FROM sqlite_sequence WHERE name='capture_events'")[0],
                             proof.state(self.journal)['source_control'][0][3])
            for store in (reference, self.journal):
                store.acknowledge_processed(['synthetic-2'])
                store.acknowledge_processed(['synthetic-2'])
            self.assertEqual(reference.pending_counts(), self.journal.pending_counts())

    def test_production_and_wrong_sql_identity_are_rejected(self):
        with self.assertRaises(core.CaptureSQLError):
            core.PostgresCaptureJournal('sentinel', self.factory)
        wrong = core.PostgresCaptureJournal(DATABASE, lambda: Connection(self.dest, database='sentinel'))
        with self.assertRaises(core.CaptureSQLError) as error:
            wrong.initialize_synthetic()
        self.assertEqual(error.exception.code, 'destino_divergente')

    def test_busy_failure_has_no_partial_capture_or_secret_driver_text(self):
        self.journal.initialize_synthetic()
        before = proof.state(self.journal)
        busy = core.PostgresCaptureJournal(DATABASE, lambda: Connection(self.dest, busy=True))
        with self.assertRaises(core.CaptureSQLError) as error:
            busy.append(proof.batch([1]))
        self.assertEqual(error.exception.code, 'ocupado')
        self.assertNotIn('private', str(error.exception))
        self.assertEqual(proof.state(self.journal), before)

    def test_counter_exhaustion_rolls_back_even_an_earlier_insert_in_the_batch(self):
        self.journal.initialize_synthetic()
        with self.journal._cursor(write=True) as cursor:
            cursor.execute("UPDATE operacional.alertad_v2_source_control SET autoincrement_highwater=%s WHERE store_kind='capture'",
                           (core.MAX_INTEGER - 1,))
        before = proof.state(self.journal)
        with self.assertRaises(core.CaptureSQLError) as error:
            self.journal.append(proof.batch([1, 2]))
        self.assertEqual(error.exception.code, 'contador_nao_confirmado')
        self.assertEqual(proof.state(self.journal), before)

    def test_ack_iterator_itself_is_bounded_before_opening_sql(self):
        with patch.object(self.journal, 'factory', side_effect=AssertionError('no SQL for invalid iterator')):
            with self.assertRaises(ValueError):
                self.journal.acknowledge_processed(itertools.repeat('same'))

    def test_sql_grants_and_wrapper_cannot_target_production_or_change_workers(self):
        root = Path(__file__).resolve().parents[2]
        ddl = (root / 'scripts/database/sql/064_alertad_v2_capture_core.sql').read_text(encoding='utf-8')
        self.assertIn("current_database() !~ '^sentinel_alertad_v2_core_", ddl)
        self.assertIn("inet_server_port() IS DISTINCT FROM 5433", ddl)
        wrapper = (root / 'scripts/database/rehearse_alertad_v2_capture_core.ps1').read_text(encoding='utf-8')
        self.assertIn('--template=$TemplateDatabase', wrapper)
        for forbidden in ('Start-ScheduledTask', 'Stop-ScheduledTask', 'Remove-Item', 'DROP DATABASE'):
            self.assertNotIn(forbidden, wrapper)


if __name__ == '__main__':
    unittest.main()
