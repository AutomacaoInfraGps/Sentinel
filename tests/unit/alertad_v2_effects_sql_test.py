from decimal import Decimal
import unittest
from unittest.mock import patch

from services import alertad_v2_capture_sql as core
from services.alertad_v2_effects_sql import PostgresIntegratedEffects, Record
from services.alertad_v2.src.alertad_v2.integrated import IntegratedEffects
from tests.unit import alertad_v2_capture_core_test as fixtures
from tools.manual import build_alertad_v2_effect_queries as build
from scripts.database import rehearse_alertad_v2_effects as proof

DATABASE = 'sentinel_alertad_v2_effects_20261228_120000_001'
NOW, auth, pending = proof.NOW, proof.auth, proof.pending
rows_sql, rows_sqlite = proof.rows_sql, proof.rows_sqlite


class EffectsSQLTests(unittest.TestCase):
    def setUp(self):
        fixtures.CaptureCoreTests.setUp(self)
        self.factory = lambda: fixtures.Connection(self.dest, database=DATABASE)
        self.journal = core.PostgresCaptureJournal(DATABASE, self.factory)
        self.journal.initialize_synthetic()
        self.sql = PostgresIntegratedEffects(DATABASE, self.factory)
        self.sql.initialize_synthetic()
        self.reference = IntegratedEffects(self.root / 'reference-effects.db')
        self.addCleanup(self.reference.close)
        self.addCleanup(self.sql.close)

    def test_compiled_catalog_matches_actual_sdk_statements_and_native_upsert_qualification(self):
        self.assertEqual(build.generated(), build.OUTPUT.read_text(encoding='utf-8'))
        self.assertEqual(len(build.queries()), 36)
        native, table = build.compile_query('INSERT INTO window_counts VALUES(?,?,1) ON CONFLICT(account_id,protocol) DO UPDATE SET total=total+1')
        self.assertIn('total=current_row.total+1', native)

    def test_existing_rules_run_unchanged_and_match_all_twelve_tables(self):
        scenarios = [pending(*(auth('protocol-' + str(code), account='protocol', code=code) for code in (4625, 4771, 4776))),
                     pending(auth('a', seconds=-5), auth('b', seconds=-30), auth('c', seconds=-10)),
                     pending(auth('negotiation', account='negotiation', status='0x19'))]
        for rows in scenarios:
            for store in (self.reference, self.sql):
                store.apply(rows, now=NOW)
                store.apply(rows, now=NOW)
            self.assertEqual(rows_sql(self.sql), rows_sqlite(self.reference))
        self.assertEqual(self.sql.account('protocol')['failures_hour'], 1)
        self.assertEqual(self.sql.account('negotiation')['failures_total'], 0)
        self.assertEqual(len(self.sql.alerts()), 1)

    def test_unknown_statement_is_rejected_and_mid_commit_failure_preserves_business_state(self):
        before = rows_sql(self.sql)
        with self.assertRaises(core.CaptureSQLError):
            with self.sql._transaction():
                self.sql._connection.execute('DELETE FROM accounts')
        self.assertEqual(rows_sql(self.sql), before)
        with patch.object(self.sql, '_commit', side_effect=RuntimeError('private failure')):
            with self.assertRaises(core.CaptureSQLError):
                self.sql.apply(pending(auth('new')), now=NOW)
        self.assertEqual(rows_sql(self.sql), before)

    def test_native_numeric_aggregate_codec_never_truncates_and_hides_internal_order(self):
        row = Record(('source_order', 'delta', 'name'), (99, Decimal('-2'), 'synthetic'))
        self.assertEqual(dict(row), {'delta': -2, 'name': 'synthetic'})
        for value in (Decimal('1.5'), Decimal('NaN'), Decimal(2**63)):
            with self.assertRaises(core.CaptureSQLError):
                Record(('delta',), (value,))

    def test_native_golden_scenarios_through_explicit_transport_double(self):
        # A separate empty model; initialize and compare exactly as the native harness.
        with self.factory() as connection:
            for name in core.STORES['capture']['tables']:
                connection.raw.execute('DELETE FROM alertad_v2_capture_' + name)
            connection.raw.execute('DELETE FROM alertad_v2_table_control')
            connection.raw.execute('DELETE FROM alertad_v2_source_control')
        result = proof.exercise(DATABASE, self.factory, check_contention=False)
        self.assertTrue(result['regras_e_doze_tabelas_conferem_com_referencia_sqlite'])
        self.assertTrue(result['ack_apos_efeito_e_replay_apos_interrupcao_conferidos'])
        self.assertFalse(result['disputa_e_snapshot_postgresql_conferidos'])

    def test_diagnostic_collection_cannot_silently_truncate_large_result(self):
        for account in ('one', 'two'):
            self.sql.apply(pending(*(auth(account + str(n), account=account) for n in range(3))), now=NOW)
        with patch('services.alertad_v2_effects_sql.MAX_READ_ROWS', 1):
            with self.assertRaises(core.CaptureSQLError) as error:
                self.sql.alerts()
        self.assertEqual(error.exception.code, 'leitura_exige_paginacao')

    def test_allocator_collision_is_not_mistaken_for_an_existing_business_alert(self):
        self.sql.apply(pending(*(auth('first-' + str(n), account='first') for n in range(3))), now=NOW)
        with self.journal._cursor(write=True, resource='effects') as cursor:
            cursor.execute("UPDATE operacional.alertad_v2_table_control SET source_highwater=0 WHERE store_kind='effects' AND table_name='alerts'")
        before = rows_sql(self.sql)
        with self.assertRaises(core.CaptureSQLError):
            self.sql.apply(pending(*(auth('second-' + str(n), account='second') for n in range(3))), now=NOW)
        self.assertEqual(rows_sql(self.sql), before)


if __name__ == '__main__':
    unittest.main()
