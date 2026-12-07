from contextlib import redirect_stdout
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import io
import json
import os
import unittest
from unittest.mock import MagicMock, patch

from scripts.database import audit_switch_postgres as audit
from services.operational_postgres import SnapshotError
from services.operational_switch_postgres import prepare_switch_snapshot
from tests.unit.operational_switch_catalog_test import cache, regionals


class SwitchPostgresAuditTest(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 7, 19, tzinfo=timezone.utc)
        self.snapshot = prepare_switch_snapshot(cache(), regionals(), self.now, True)
        self.row = self.snapshot.rows[0]
        self.marker = (self.snapshot.published_at, self.snapshot.digest)

    def compare(self, rows=None, snapshot=None, marker=None):
        return audit.compare_rows(snapshot or self.snapshot,
                                  rows if rows is not None else [(*self.row, True)],
                                  marker if marker is not None else self.marker)

    def altered(self, **changes):
        row = list(self.row)
        for key, value in changes.items():
            row[audit.COLUMNS.index(key)] = value
        return (*row, True)

    def test_equal_marker_does_not_replace_full_row_comparison(self):
        result = self.compare()
        self.assertTrue(result['marcador_confere_com_publicacao'])
        self.assertTrue(result['conteudo_integral_confere'])
        self.assertEqual(result['comparacao']['mesma_tentativa_e_evidencia'], 1)
        result = self.compare([self.altered(status='offline')])
        self.assertTrue(result['marcador_confere_com_publicacao'])
        self.assertFalse(result['conteudo_integral_confere'])
        self.assertFalse(result['sem_divergencias_estruturais_ou_conflitos'])
        self.assertEqual(result['comparacao']['conflito_na_mesma_tentativa'], 1)

    def test_observation_order_is_classified_without_writing_or_inventing_dates(self):
        for delta, category in ((-30, 'publicacao_mais_nova'), (30, 'banco_mais_novo')):
            result = self.compare([self.altered(ultima_verificacao=self.row[16] + timedelta(seconds=delta))])
            self.assertEqual(result['comparacao'][category], 1)
            self.assertEqual(result['comparacao']['conflito_na_mesma_tentativa'], 0)
            self.assertEqual(result['defasagem_maxima_banco_para_publicacao_segundos'], 30 if delta < 0 else 0)

    def test_same_attempt_maintenance_and_alert_changes_are_conflicts(self):
        for changes in ({'em_manutencao': True}, {'maintenance_scope': 'host'}, {'alertas_ativos': 99}):
            result = self.compare([self.altered(**changes)])
            self.assertEqual(result['comparacao']['conflito_na_mesma_tentativa'], 1)
            self.assertEqual(result['comparacao']['status_manutencao_ou_alertas_divergentes'], 1)

    def test_bindings_and_metadata_are_compared_even_when_status_matches(self):
        for changes in ({'codigo_regional': None, 'vinculo_regional': 'ausente'}, {'modelo': 'changed'}):
            result = self.compare([self.altered(**changes)])
            self.assertEqual(result['comparacao']['cadastro_divergente'], 1)
            self.assertEqual(result['comparacao']['status_manutencao_e_alertas_iguais'], 1)
            self.assertFalse(result['sem_divergencias_estruturais_ou_conflitos'])

    def test_missing_and_historical_records_are_not_deleted_or_declared_offline(self):
        result = self.compare([(*self.row, False)])
        self.assertEqual(result['registros_historicos_preservados'], 1)
        self.assertEqual(result['ausentes_no_banco'], 1)
        self.assertEqual(result['switches_presentes_no_banco'], 0)
        self.assertEqual(result['por_status_no_banco'], {})
        self.assertFalse(result['conteudo_integral_confere'])

    def test_incremental_publication_does_not_require_removing_other_present_rows(self):
        rows = [(*self.row, True), self.altered(id_origem='999')]
        self.assertFalse(self.compare(rows)['sem_divergencias_estruturais_ou_conflitos'])
        result = self.compare(rows, snapshot=replace(self.snapshot, full_inventory=False))
        self.assertEqual(result['presentes_fora_da_publicacao'], 1)
        self.assertTrue(result['sem_divergencias_estruturais_ou_conflitos'])

    def test_duplicate_ips_never_merge_composite_identities(self):
        second = self.altered(id_origem='999')[:-1]
        snapshot = replace(self.snapshot, rows=(self.row, second))
        result = self.compare([(*self.row, True), (*second, True)], snapshot=snapshot)
        self.assertEqual(result['grupos_de_ip_repetido_no_banco_sem_fusao'], 1)
        self.assertEqual(result['switches_presentes_no_banco'], 2)
        self.assertTrue(result['conteudo_integral_confere'])

    def test_invalid_rows_dates_and_duplicate_identities_are_rejected(self):
        for rows in ([self.row], [(*self.row, 1)], [(*self.row, True), (*self.row, True)],
                     [self.altered(ultima_verificacao=self.now.replace(tzinfo=None))]):
            with self.subTest(rows=rows), self.assertRaises(SnapshotError):
                self.compare(rows)

    def test_missing_dates_are_unknown_not_same_attempt(self):
        null_row = self.altered(ultima_verificacao=None)[:-1]
        snapshot = replace(self.snapshot, rows=(null_row,))
        result = self.compare([(*null_row, True)], snapshot=snapshot)
        self.assertEqual(result['comparacao']['sem_data_comparavel'], 1)
        self.assertEqual(result['comparacao']['mesma_tentativa_e_evidencia'], 0)

    def test_database_uses_consistent_read_only_transaction_and_exact_source(self):
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        cursor.fetchone.return_value = self.marker
        cursor.fetchall.return_value = [(*self.row, True)]
        with patch.object(audit, '_identity') as identity:
            result = audit.inspect_rows(connection, self.snapshot)
        identity.assert_called_once_with(cursor)
        statements = cursor.execute.call_args_list
        self.assertIn('REPEATABLE READ, READ ONLY', statements[0].args[0])
        self.assertIn('statement_timeout', statements[1].args[0])
        self.assertIn('host(ip)', statements[-1].args[0])
        self.assertEqual(statements[-1].args[1], (audit.SOURCE,))
        self.assertTrue(all(call.args[0].strip().startswith(('SET ', 'SELECT ')) for call in statements))
        self.assertTrue(result['conteudo_integral_confere'])

    def test_cli_guards_machine_and_hml_before_file_or_credentials(self):
        for machine, mode in (('OTHER', 'production'), ('RIGEL', 'hml'), ('RIGEL', 'prodution')):
            with patch.dict(os.environ, {'COMPUTERNAME': machine, 'SENTINEL_RUNTIME_MODE': mode}), \
                    patch.object(audit, 'load_switch_publication') as load, \
                    patch.object(audit, 'connect_collector') as connect, redirect_stdout(io.StringIO()):
                self.assertEqual(audit.main([]), 1)
            load.assert_not_called()
            connect.assert_not_called()

    def test_cli_exports_only_summary_and_never_queries_zabbix_or_writes(self):
        with patch.dict(os.environ, {'COMPUTERNAME': 'RIGEL', 'SENTINEL_RUNTIME_MODE': 'production'}), \
                patch.object(audit, 'load_switch_publication', return_value=self.snapshot), \
                patch.object(audit, 'connect_collector') as connect, \
                patch.object(audit, 'inspect_rows', return_value=self.compare()), \
                redirect_stdout(io.StringIO()) as output:
            self.assertEqual(audit.main([]), 0)
        connect.assert_called_once_with(read_only=True)
        result = json.loads(output.getvalue())
        self.assertTrue(result['postgresql_acessado'])
        for key in ('coletor_executado', 'zabbix_consultado', 'jobs_executados',
                    'arquivos_modificados', 'leitura_das_telas_alterada', 'identidades_ips_e_credenciais_exportados'):
            self.assertFalse(result[key])
        for value in ('PRIVATE', 'Switch A', '192.0.2.1', 'TLSV_POA'):
            self.assertNotIn(value, output.getvalue())

    def test_sql_and_publication_errors_are_sanitized(self):
        for stage in ('load', 'connect'):
            with patch.dict(os.environ, {'COMPUTERNAME': 'RIGEL', 'SENTINEL_RUNTIME_MODE': 'production'}), \
                    patch.object(audit, 'load_switch_publication', return_value=self.snapshot) as load, \
                    patch.object(audit, 'connect_collector') as connect, redirect_stdout(io.StringIO()) as output:
                (load if stage == 'load' else connect).side_effect = RuntimeError('PRIVATE_password_and_path')
                self.assertEqual(audit.main([]), 1)
            self.assertNotIn('PRIVATE', output.getvalue())


if __name__ == '__main__':
    unittest.main()
