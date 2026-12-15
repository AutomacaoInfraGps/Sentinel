"""Reconcile declared replication evidence without querying AD or exporting identities."""

from copy import deepcopy
from dataclasses import replace
from datetime import timedelta
import io
import json
import os
from pathlib import Path
import unittest
from unittest.mock import MagicMock, patch

from scripts.database import audit_replication_postgres as audit
from services import operational_replication
from tests.unit import operational_replication_shadow_test as fixtures


class ReplicationPostgresAuditTest(unittest.TestCase):
    def setUp(self):
        fixtures.ReplicationShadowTests.setUp(self)
        catalog = self.snapshot.catalog
        self.source_row = (catalog.source_sha256, catalog.digest, catalog.source_timezone,
                           catalog.publication_text, catalog.publication, dict(catalog.totals))
        self.rows = [(*row, True) for row in catalog.rows]
        self.errors = [(*row, True) for row in catalog.errors]
        self.marker = (self.snapshot.captured_at, self.snapshot.digest, self.snapshot.config_hash)

    def compare(self, **changes):
        return audit.compare_rows(changes.get('snapshot', self.snapshot), changes.get('source', self.source_row),
                                  changes.get('rows', self.rows), changes.get('errors', self.errors),
                                  changes.get('marker', self.marker))

    def test_exact_content_covers_both_sections_errors_totals_and_marker_without_exporting_values(self):
        result = self.compare()
        self.assertTrue(result['conteudo_publicado_confere_com_sql'])
        self.assertEqual(result['registros_no_cache'], 2)
        self.assertEqual(result['controladores_distintos_no_cache'], 1)
        self.assertTrue(result['totais_declarados_conferem'])
        self.assertTrue(result['publicacao_nao_comprova_coleta_ad'])
        self.assertTrue(result['ultima_replicacao_nao_comprova_sucesso'])
        for sensitive in ('PRIVATE', 'example.test', str(self.root), '1722'):
            self.assertNotIn(sensitive, json.dumps(result))

    def test_fresh_audit_capture_does_not_require_same_capture_time_as_sql_marker(self):
        later = replace(self.snapshot, captured_at=self.snapshot.captured_at + timedelta(minutes=5))
        self.assertTrue(self.compare(snapshot=later)['conteudo_publicado_confere_com_sql'])

    def test_status_counters_delta_details_and_order_are_compared_even_with_equal_counts_and_marker(self):
        for index, value in ((0, 99), (4, 'error'), (5, 'OTHER'), (6, 5), (7, 1), (8, 2), (9, 6), (12, 'PRIVATE_CHANGED')):
            rows = deepcopy(self.rows)
            row = list(rows[0])
            row[index] = value
            rows[0] = tuple(row)
            result = self.compare(rows=rows)
            self.assertFalse(result['conteudo_publicado_confere_com_sql'])
            self.assertEqual(result['comparacao_observacoes']['divergencias_por_campo'], {audit.FIELDS[index]: 1})
            self.assertTrue(result['conteudo_divergente_na_mesma_publicacao'])

    def test_missing_sections_are_not_merged_with_the_other_section_of_the_same_controller(self):
        result = self.compare(rows=self.rows[:1])
        self.assertEqual(result['controladores_distintos_no_banco'], 1)
        self.assertEqual(result['comparacao_observacoes']['ausentes_no_banco'], 1)
        self.assertFalse(result['conteudo_publicado_confere_com_sql'])

    def test_full_native_name_is_not_shortened_or_matched_by_a_similar_host_name(self):
        rows = deepcopy(self.rows)
        row = list(rows[0])
        row[1] = 'DC_PRIVATE.other.test'
        row[2] = row[1].casefold()
        rows[0] = tuple(row)
        result = self.compare(rows=rows)
        self.assertEqual(result['comparacao_observacoes']['ausentes_no_banco'], 1)
        self.assertEqual(result['comparacao_observacoes']['presentes_fora_do_cache'], 1)

    def test_historical_observations_and_errors_are_preserved_but_not_adopted(self):
        row = list(self.rows[0])
        row[1], row[2], row[0], row[-1] = 'OLD.test', 'old.test', 99, False
        result = self.compare(rows=[*self.rows, tuple(row)], errors=[*self.errors, (99, 'PRIVATE_OLD_ERROR', False)])
        self.assertTrue(result['conteudo_publicado_confere_com_sql'])
        self.assertEqual(result['registros_historicos_preservados'], 1)
        self.assertEqual(result['erros_historicos_preservados'], 1)

    def test_operational_error_text_and_order_are_compared_without_exposing_the_message(self):
        for errors in ([], [(1, 'PRIVATE_CHANGED', True)], [(2, 'PRIVATE_CHANGED', True)]):
            result = self.compare(errors=errors)
            self.assertFalse(result['comparacao_erros_operacionais']['conteudo_confere'])
            self.assertFalse(result['conteudo_publicado_confere_com_sql'])
            self.assertNotIn('PRIVATE', json.dumps(result))

    def test_unknown_last_replication_and_missing_counter_remain_unknown_not_zero(self):
        catalog = fixtures.build(fixtures.payload(servidores=[fixtures.row(ultima_replicacao=None, falhas=None)]))
        snapshot = operational_replication.prepare_replication_snapshot(catalog, self.source, fixtures.NOW)
        source = (catalog.source_sha256, catalog.digest, catalog.source_timezone, catalog.publication_text,
                  catalog.publication, dict(catalog.totals))
        marker = (snapshot.captured_at, snapshot.digest, snapshot.config_hash)
        result = self.compare(snapshot=snapshot, source=source, rows=[(*catalog.rows[0], True)], marker=marker)
        self.assertTrue(result['conteudo_publicado_confere_com_sql'])
        row = list(catalog.rows[0])
        row[7] = 0
        result = self.compare(snapshot=snapshot, source=source, rows=[(*row, True)], marker=marker)
        self.assertEqual(result['comparacao_observacoes']['divergencias_por_campo'], {'falhas_declaradas': 1})

    def test_declared_totals_are_verified_without_recomputing_from_row_count(self):
        source = list(self.source_row)
        source[5] = dict(source[5], total_servidores=2)
        result = self.compare(source=source)
        self.assertFalse(result['totais_declarados_conferem'])
        self.assertEqual(result['campos_da_fonte_divergentes'], ['totais_declarados'])
        self.assertFalse(result['conteudo_publicado_confere_com_sql'])

    def test_missing_changed_or_wrong_configuration_marker_does_not_approve_equal_rows(self):
        for marker in (None, (self.marker[0], '0' * 64, self.marker[2]), (self.marker[0], self.marker[1], '0' * 64)):
            result = self.compare(marker=marker)
            self.assertFalse(result['marcador_confere_com_cache'])
            self.assertFalse(result['conteudo_publicado_confere_com_sql'])

    def test_source_publication_lag_is_reported_separately_from_same_publication_conflict(self):
        source = list(self.source_row)
        source[3] = '2026-11-18T10:00:00'
        source[4] = source[4].replace(minute=0, second=0)
        result = self.compare(source=source)
        self.assertTrue(result['cache_com_publicacao_mais_nova'])
        self.assertFalse(result['conteudo_divergente_na_mesma_publicacao'])

    def test_invalid_flags_bool_counters_duplicates_and_inconsistent_dates_are_rejected(self):
        for index, value in ((-1, 1), (6, True), (7, -1), (11, self.rows[0][11].replace(tzinfo=None)),
                             (10, 'PRIVATE_DATE'), (2, 'WRONG_IDENTITY')):
            row = list(self.rows[0])
            row[index] = value
            with self.assertRaises(ValueError):
                self.compare(rows=[tuple(row), self.rows[1]])
        with self.assertRaises(ValueError):
            self.compare(rows=[*self.rows, self.rows[0]])
        with self.assertRaises(ValueError):
            self.compare(errors=[*self.errors, *self.errors])

    def test_future_markers_and_sql_publications_are_blocked(self):
        with self.assertRaises(ValueError):
            self.compare(marker=(fixtures.NOW + timedelta(days=1), *self.marker[1:]))

    def test_inspection_uses_bulk_repeatable_read_only_queries_without_execution_or_commit(self):
        connection, cursor = MagicMock(), MagicMock()
        connection.cursor.return_value.__enter__.return_value = cursor
        cursor.fetchone.side_effect = [fixtures.IDENTITY, self.source_row, self.marker]
        cursor.fetchall.side_effect = [self.rows, self.errors]
        self.assertTrue(audit.inspect_rows(connection, self.snapshot)['conteudo_publicado_confere_com_sql'])
        queries = [call.args[0] for call in cursor.execute.call_args_list]
        self.assertEqual(queries[0], 'SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        self.assertTrue(all(query.startswith(('SELECT ', 'SET ')) for query in queries))
        self.assertEqual(sum('FROM operacional.observacoes_replicacao_ad' in query for query in queries), 1)
        connection.commit.assert_not_called()

    def test_cli_guards_context_before_source_sql_and_sanitizes_driver_errors(self):
        for host, mode in (('DEV', 'production'), ('RIGEL', 'hml')):
            with patch.dict(os.environ, {'COMPUTERNAME': host, 'SENTINEL_RUNTIME_MODE': mode}), \
                    patch.object(audit, 'read_current_snapshot') as read, patch.object(audit, 'connect_collector') as connect, \
                    patch('sys.stdout', new_callable=io.StringIO):
                self.assertEqual(audit.main([]), 1)
            read.assert_not_called()
            connect.assert_not_called()
        original = self.source.read_bytes()
        with patch.dict(os.environ, {'COMPUTERNAME': 'RIGEL', 'SENTINEL_RUNTIME_MODE': 'production'}), \
                patch.object(audit, 'read_current_snapshot', return_value=self.snapshot), \
                patch.object(audit, 'connect_collector') as connect, \
                patch.object(audit, 'inspect_rows', return_value=self.compare()) as inspect, \
                patch('sys.stdout', new_callable=io.StringIO) as output:
            self.assertEqual(audit.main([]), 0)
            connect.assert_called_once_with(read_only=True)
            self.assertNotIn('PRIVATE', output.getvalue())
            inspect.side_effect = RuntimeError('SECRET_PRIVATE_DRIVER')
            output.truncate(0)
            output.seek(0)
            self.assertEqual(audit.main([]), 1)
            self.assertNotIn('SECRET_PRIVATE_DRIVER', output.getvalue())
        self.assertEqual(self.source.read_bytes(), original)


if __name__ == '__main__':
    unittest.main()
