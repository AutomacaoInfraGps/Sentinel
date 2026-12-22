"""Full firewall/license comparison is read-only and reports aggregates, not identities."""

from datetime import timedelta
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from scripts.database import audit_firewall_postgres as audit
from services.operational_postgres import SnapshotError, prepare_snapshot


def payload():
    return {
        'success': True, 'atualizado_em': '2026-12-08T14:00:00-03:00',
        'firewalls_por_regional': {'REG_PRIVATE': [{
            'serial': 'SERIAL_PRIVATE', 'nome': 'NAME_PRIVATE', 'hostname': 'HOST_PRIVATE',
            'ip': '192.0.2.1', 'model': 'MODEL_PRIVATE', 'firmware': '7.4.13',
            'ultima_verificacao': '2026-12-08T13:59:00', 'status': 'warning',
            'status_disponibilidade': 'online', 'password': 'SECRET_PRIVATE',
            'licencas': [{'nome': 'FortiCare', 'tipo': 'forticare', 'origem': 'proxy',
                         'status': 'registered', 'expiracao': '2026-12-08', 'dias_restantes': 0,
                         'notificacao_critica': True, 'notificacao_expirada': False,
                         'status_indisponivel': False}],
        }]},
    }


class OperationalFirewallPostgresAuditTest(unittest.TestCase):
    def setUp(self):
        self.payload = payload()
        self.prepare()

    def prepare(self):
        self.snapshot = prepare_snapshot(self.payload)
        self.firewalls = [(*row[:11], True) for row in self.snapshot.firewalls]
        self.licenses = [(row[1], *license, True) for row in self.snapshot.firewalls for license in row[11]]
        self.marker = (self.snapshot.published_at, self.snapshot.digest)

    def compare(self, **kwargs):
        return audit.compare_rows(self.snapshot, kwargs.get('firewalls', self.firewalls),
                                  kwargs.get('licenses', self.licenses), kwargs.get('marker', self.marker))

    def test_exact_rows_and_marker_match_without_exporting_identities(self):
        result = self.compare()
        self.assertTrue(result['conteudo_integral_confere'])
        self.assertTrue(result['marcador_confere_com_cache'])
        self.assertEqual(result['comparacao_firewalls']['linhas_integralmente_iguais'], 1)
        self.assertEqual(result['comparacao_licencas']['linhas_integralmente_iguais'], 1)
        self.assertFalse(result['cache_e_banco_capturados_atomicamente'])
        for value in ('PRIVATE', '192.0.2.1', '7.4.13'):
            self.assertNotIn(value, json.dumps(result))

    def test_equal_marker_and_counts_do_not_hide_firmware_status_and_binding_differences(self):
        for index, value, field in ((0, 'REG_OTHER', 'codigo_regional'), (6, 'changed', 'firmware'),
                                    (8, 'offline', 'status'), (9, 'offline', 'status_disponibilidade')):
            row = list(self.firewalls[0])
            row[index] = value
            result = self.compare(firewalls=[tuple(row)])
            self.assertFalse(result['conteudo_integral_confere'])
            self.assertTrue(result['marcador_confere_com_cache'])
            self.assertEqual(result['comparacao_firewalls']['divergencias_por_campo'], {field: 1})
            self.assertEqual(result['comparacao_firewalls']['conflito_na_mesma_coleta'], 1)

    def test_license_expiry_days_flags_and_evidence_are_compared_independently(self):
        for index, value, field in ((3, 'expired', 'status'), (6, None, 'expiracao_data'),
                                    (7, 1, 'dias_restantes_coletados'), (9, False, 'notificacao_critica'),
                                    (10, True, 'notificacao_expirada'), (11, True, 'status_indisponivel'),
                                    (12, True, 'dados_anteriores'), (14, 'registered', 'status_ultima_coleta_valida')):
            row = list(self.licenses[0])
            row[index] = value
            result = self.compare(licenses=[tuple(row)])
            self.assertFalse(result['conteudo_integral_confere'])
            self.assertEqual(result['comparacao_licencas']['divergencias_por_campo'], {field: 1})

    def test_zero_day_and_unknown_expiry_are_not_conflated_or_recomputed(self):
        self.assertEqual(self.licenses[0][7], 0)
        self.assertIsNotNone(self.licenses[0][6])
        self.assertEqual(self.compare()['licencas_sem_vencimento_conhecido_no_cache'], 0)
        self.payload['firewalls_por_regional']['REG_PRIVATE'][0]['licencas'][0]['expiracao'] = 0
        self.prepare()
        self.assertEqual(self.licenses[0][7], 0)
        self.assertEqual(self.compare()['licencas_sem_vencimento_conhecido_no_cache'], 1)

    def test_previous_license_uses_last_valid_collection_not_new_attempt(self):
        license = self.payload['firewalls_por_regional']['REG_PRIVATE'][0]['licencas'][0]
        license.update(dados_anteriores=True, ultima_coleta_valida='2026-12-01T10:00:00-03:00',
                       status='indisponivel', status_ultima_coleta_valida='registered')
        self.prepare()
        self.assertEqual(self.licenses[0][8], self.licenses[0][13])
        self.assertEqual(self.licenses[0][8].day, 1)
        self.assertEqual(self.compare()['licencas_com_dados_anteriores_no_cache'], 1)
        license.pop('ultima_coleta_valida')
        self.prepare()
        self.assertIsNone(self.licenses[0][8])
        self.assertEqual(self.compare()['licencas_sem_coleta_conhecida_no_cache'], 1)

    def test_expiry_instant_and_date_remain_distinct(self):
        license = self.payload['firewalls_por_regional']['REG_PRIVATE'][0]['licencas'][0]
        for expiry in ('08/12/2026', '2026-12-08T12:00:00Z', 1796731200):
            license['expiracao'] = expiry
            self.prepare()
            self.assertTrue(self.compare()['conteudo_integral_confere'])
            self.assertEqual(self.licenses[0][5] is not None, not isinstance(expiry, str) or 'T' in expiry)

    def test_missing_extra_and_historical_rows_are_counted_without_deletion_or_adoption(self):
        historical = list(self.firewalls[0])
        historical[1], historical[-1] = 'HISTORICAL_PRIVATE', False
        historical_license = list(self.licenses[0])
        historical_license[0], historical_license[-1] = 'HISTORICAL_PRIVATE', False
        result = self.compare(firewalls=self.firewalls + [tuple(historical)],
                              licenses=self.licenses + [tuple(historical_license)])
        self.assertTrue(result['conteudo_integral_confere'])
        self.assertEqual(result['firewalls_historicos_preservados'], 1)
        self.assertEqual(result['licencas_historicas_preservadas'], 1)
        self.assertEqual(self.compare(firewalls=[])['comparacao_firewalls']['ausentes_no_banco'], 1)
        extra = list(self.firewalls[0])
        extra[1] = 'EXTRA_PRIVATE'
        self.assertEqual(self.compare(firewalls=self.firewalls + [tuple(extra)])['comparacao_firewalls']['extras_no_banco'], 1)

    def test_license_presence_and_parent_consistency_are_reported(self):
        result = self.compare(licenses=[])
        self.assertEqual(result['indicador_licencas_informadas_divergente_no_banco'], 1)
        result = self.compare(firewalls=[])
        self.assertEqual(result['licencas_presentes_sem_firewall_presente'], 1)

    def test_duplicate_identities_invalid_presence_and_naive_dates_fail_closed(self):
        naive = list(self.firewalls[0])
        naive[7] = naive[7].replace(tzinfo=None)
        for rows in (self.firewalls * 2, [tuple(naive)], [(*self.firewalls[0][:-1], 1)]):
            with self.assertRaises(SnapshotError):
                self.compare(firewalls=rows)
        for rows in (self.licenses * 2, [(*self.licenses[0][:-1], 'true')]):
            with self.assertRaises(SnapshotError):
                self.compare(licenses=rows)

    def test_markers_and_observation_age_are_independent(self):
        self.assertFalse(self.compare(marker=None)['marcador_confere_com_cache'])
        self.assertFalse(self.compare(marker=(self.marker[0], 'a' * 64))['marcador_confere_com_cache'])
        for shift, field in ((-1, 'origem_mais_nova'), (1, 'banco_mais_novo')):
            row = list(self.firewalls[0])
            row[7] += timedelta(seconds=shift)
            self.assertEqual(self.compare(firewalls=[tuple(row)])['comparacao_firewalls'][field], 1)
        with self.assertRaises(SnapshotError):
            self.compare(marker=(self.marker[0].replace(tzinfo=None), self.marker[1]))

    def test_sql_transaction_is_read_only_consistent_and_contains_only_bounded_selects(self):
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        cursor.fetchone.return_value = self.marker
        cursor.fetchall.side_effect = [self.firewalls, self.licenses]
        with patch.object(audit, '_identity') as identity:
            result = audit.inspect_rows(connection, self.snapshot)
        self.assertTrue(result['conteudo_integral_confere'])
        identity.assert_called_once_with(cursor)
        statements = [call.args[0] for call in cursor.execute.call_args_list]
        self.assertEqual(statements[0], 'SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        self.assertIn("SET LOCAL statement_timeout='5s'", statements)
        self.assertTrue(all(sql.startswith(('SELECT', 'SET')) for sql in statements))
        self.assertEqual(sum(sql.startswith('SELECT') for sql in statements), 3)
        self.assertIn('host(ip)', statements[3])

    def test_wrong_runtime_is_refused_before_file_credentials_or_connection(self):
        for machine, mode in (('OTHER', 'production'), ('RIGEL', 'hml'), ('RIGEL', 'prodution')):
            with patch.dict(os.environ, {'COMPUTERNAME': machine, 'SENTINEL_RUNTIME_MODE': mode}), \
                    patch.object(Path, 'read_text') as read, patch.object(audit, 'connect_collector') as connect, \
                    patch('sys.stdout', new_callable=io.StringIO):
                self.assertEqual(audit.main([]), 1)
            read.assert_not_called()
            connect.assert_not_called()

    def test_cli_never_writes_files_runs_collectors_or_exposes_source_values(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'cache.json'
            path.write_text(json.dumps(self.payload), encoding='utf-8-sig')
            before = path.read_bytes()
            with patch.dict(os.environ, {'COMPUTERNAME': 'RIGEL', 'SENTINEL_RUNTIME_MODE': 'production'}), \
                    patch.object(audit, 'connect_collector') as connect, \
                    patch.object(audit, 'inspect_rows', return_value=self.compare()), \
                    patch('sys.stdout', new_callable=io.StringIO) as output:
                self.assertEqual(audit.main(['--cache', str(path)]), 0)
            connect.assert_called_once_with(read_only=True)
            self.assertEqual(path.read_bytes(), before)
            self.assertEqual(list(Path(directory).iterdir()), [path])
            report = json.loads(output.getvalue())
            for key in ('coletor_executado', 'equipamentos_consultados', 'arquivos_modificados', 'leitura_das_telas_alterada'):
                self.assertFalse(report[key])
            self.assertNotIn('PRIVATE', output.getvalue())
            self.assertNotIn('192.0.2.1', output.getvalue())

    def test_sql_or_source_errors_are_sanitized(self):
        with patch.dict(os.environ, {'COMPUTERNAME': 'RIGEL', 'SENTINEL_RUNTIME_MODE': 'production'}), \
                patch.object(Path, 'read_text', side_effect=OSError('SECRET_PRIVATE_PATH')), \
                patch('sys.stdout', new_callable=io.StringIO) as output:
            self.assertEqual(audit.main([]), 1)
        self.assertNotIn('SECRET_PRIVATE', output.getvalue())
        with patch.dict(os.environ, {'COMPUTERNAME': 'RIGEL', 'SENTINEL_RUNTIME_MODE': 'production'}), \
                patch.object(Path, 'read_text', return_value=json.dumps(self.payload)), \
                patch.object(audit, 'connect_collector', side_effect=RuntimeError('SECRET_PRIVATE_SQL')), \
                patch('sys.stdout', new_callable=io.StringIO) as output:
            self.assertEqual(audit.main([]), 1)
        self.assertNotIn('SECRET_PRIVATE', output.getvalue())


if __name__ == '__main__':
    unittest.main()
