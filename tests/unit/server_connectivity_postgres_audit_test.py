import copy
from datetime import datetime, timedelta, timezone
import json
import unittest
from unittest.mock import Mock, patch

from scripts.database import audit_server_connectivity_postgres as audit
from scripts.database.import_firewall_cache import ImportErrorSafe


NOW = datetime(2026, 12, 4, 12, tzinfo=timezone.utc)


def row(identifier='private-id', status='online', age=10):
    attempt = NOW - timedelta(seconds=age)
    return ('test-source', 'REG_PRIVATE', identifier, '192.0.2.10', NOW,
            attempt, True, status, attempt, 0.1, None)


class ConnectivityPostgresAuditTest(unittest.TestCase):
    def compare(self, incoming, stored):
        return audit.compare_observations(incoming, stored, NOW)

    def test_freeze_time_difference_does_not_mean_new_measurement(self):
        incoming = row()
        stored = list(incoming)
        stored[4] -= timedelta(minutes=1)
        result = self.compare([incoming], [tuple(stored) + (True,)])
        self.assertEqual(result['comparacao']['mesma_tentativa_e_evidencia'], 1)
        self.assertTrue(result['sem_divergencias_estruturais_ou_conflitos'])

    def test_newer_cache_status_is_lag_not_same_attempt_conflict(self):
        result = self.compare([row(status='offline')], [row(age=40) + (True,)])
        self.assertEqual(result['comparacao']['cache_mais_novo'], 1)
        self.assertEqual(result['comparacao']['status_diferentes_com_cache_mais_novo'], 1)
        self.assertEqual(result['defasagem_maxima_banco_para_cache_segundos'], 30)
        self.assertTrue(result['sem_divergencias_estruturais_ou_conflitos'])

    def test_database_can_advance_after_cache_capture(self):
        result = self.compare([row(age=40)], [row() + (True,)])
        self.assertEqual(result['comparacao']['banco_mais_novo'], 1)
        self.assertFalse(result['snapshot_atomico_entre_cache_e_banco'])

    def test_same_attempt_with_changed_status_is_conflict(self):
        result = self.compare([row(status='offline')], [row() + (True,)])
        self.assertEqual(result['comparacao']['conflito_na_mesma_tentativa'], 1)
        self.assertEqual(result['comparacao']['conflito_na_mesma_confirmacao'], 1)
        self.assertFalse(result['sem_divergencias_estruturais_ou_conflitos'])

    def test_inconclusive_retains_old_confirmation_without_false_conflict(self):
        incoming = list(row(age=40))
        incoming[5] = NOW - timedelta(seconds=10)
        incoming[6] = False
        incoming[10] = 'erro_execucao_ping'
        result = self.compare([tuple(incoming)], [row(age=40) + (True,)])
        self.assertEqual(result['comparacao']['status_confirmados_iguais'], 1)
        self.assertEqual(result['comparacao']['conflito_na_mesma_confirmacao'], 0)

    def test_ip_mismatch_is_not_compared_or_fused(self):
        stored = list(row())
        stored[3] = '192.0.2.11'
        result = self.compare([row()], [tuple(stored) + (True,)])
        self.assertEqual(result['comparacao']['ip_divergente'], 1)
        self.assertEqual(result['comparacao']['mesma_tentativa_e_evidencia'], 0)

    def test_missing_and_extra_present_rows_are_reported_but_history_is_preserved(self):
        result = self.compare([row()], [row('extra-private') + (True,), row('retired') + (False,)])
        self.assertEqual(result['comparacao']['ausentes_no_banco'], 1)
        self.assertEqual(result['comparacao']['presentes_no_banco_fora_da_captura'], 1)
        self.assertEqual(result['registros_historicos_preservados'], 1)
        self.assertFalse(result['sem_divergencias_estruturais_ou_conflitos'])

    def test_stale_bank_measurement_is_reported(self):
        result = self.compare([row()], [row(age=100) + (True,)])
        self.assertEqual(result['comparacao']['tentativa_banco_acima_60s'], 1)

    def test_duplicate_identity_is_rejected(self):
        with self.assertRaises(ImportErrorSafe):
            self.compare([row(), row()], [row() + (True,)])

    def test_aggregate_output_does_not_export_identity_or_address(self):
        incoming, stored = [row()], [row() + (True,)]
        before = copy.deepcopy((incoming, stored))
        text = json.dumps(self.compare(incoming, stored))
        for private in ('private-id', 'REG_PRIVATE', '192.0.2.10'):
            self.assertNotIn(private, text)
        self.assertEqual((incoming, stored), before)

    def test_sql_inspection_is_read_only_and_has_statement_timeout(self):
        connection, cursor = Mock(), Mock()
        connection.cursor.return_value.__enter__ = Mock(return_value=cursor)
        connection.cursor.return_value.__exit__ = Mock(return_value=False)
        catalog = Mock()
        catalog.rows = {'conectividade_servidores': [row()],
                        'fontes_conectividade_servidores': [('test-source', 1)]}
        with patch.object(audit, '_identity'), \
                patch.object(audit, '_state', return_value=(('test-source', 1), None, [row() + (True,)])), \
                patch.object(audit, 'destination_status', return_value={'destino_compativel': True}):
            audit.inspect(connection, catalog)
        sql = [call.args[0] for call in cursor.execute.call_args_list]
        self.assertIn('READ ONLY', sql[0])
        self.assertIn('statement_timeout', sql[1])


if __name__ == '__main__':
    unittest.main()
