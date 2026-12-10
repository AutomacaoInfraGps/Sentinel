"""AP audit compares all published fields without writes or identity disclosure."""

from copy import deepcopy
from datetime import timedelta
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from scripts.database import audit_ap_postgres as audit
from services.operational_postgres import SnapshotError
from services.operational_ap_postgres import _row_digest, prepare_ap_snapshot
from tests.unit.operational_ap_shadow_test import NOW, REGIONS, payload


class OperationalApPostgresAuditTest(unittest.TestCase):
    def setUp(self):
        self.native = payload()
        self.publication = prepare_ap_snapshot(self.native, REGIONS, NOW)
        self.controllers = [self.publication.catalog.controller[:3]]
        self.sites = list(self.publication.sites)
        self.aps = list(self.publication.catalog.aps)
        self.markers = [(*row[:2], row[11], _row_digest(self.publication, row)) for row in self.aps]

    def compare(self, **changes):
        return audit.compare_rows(self.publication, changes.get('controllers', self.controllers),
                                  changes.get('sites', self.sites), changes.get('aps', self.aps),
                                  changes.get('markers', self.markers))

    def test_exact_content_and_markers_match_without_exporting_values(self):
        result = self.compare()
        self.assertTrue(result['conteudo_publicado_confere_com_sql'])
        self.assertEqual(result['comparacao_aps']['linhas_integralmente_iguais'], 1)
        self.assertEqual(result['comparacao_sites']['linhas_integralmente_iguais'], 1)
        self.assertEqual(result['marcadores_conferidos_com_publicacao'], 1)
        self.assertFalse(result['publicacao_e_banco_capturados_atomicamente'])
        for value in ('PRIVATE', '198.51.100.1', '192.0.2.1', '00:11:22:33:44:55', '1.2.3'):
            self.assertNotIn(value, json.dumps(result))

    def test_matching_marker_and_count_cannot_hide_any_ap_field_difference(self):
        for position, replacement in ((2, 'OTHER_SITE'), (3, 'OTHER_NAME'), (4, '198.51.100.2'),
                                      (5, 'OTHER_CODE'), (6, 'OTHER_MODEL'), (7, 'OTHER_FIRMWARE'),
                                      (8, 'offline'), (9, 0), (10, 0), (12, True)):
            with self.subTest(field=audit.AP_COLUMNS[position]):
                row = list(self.aps[0])
                row[position] = replacement
                result = self.compare(aps=[row])
                self.assertEqual(result['comparacao_aps']['divergencias_por_campo'],
                                 {audit.AP_COLUMNS[position]: 1})
                self.assertEqual(result['comparacao_aps']['conflito_na_mesma_coleta'], 1)
                self.assertFalse(result['conteudo_publicado_confere_com_sql'])

    def test_site_and_binding_changes_are_independent_of_ap_marker(self):
        for position, replacement in ((2, 'OTHER_NAME'), (3, 'REG_OTHER'), (4, 'nao_encontrado')):
            row = list(self.sites[0])
            row[position] = replacement
            result = self.compare(sites=[row])
            self.assertFalse(result['conteudo_publicado_confere_com_sql'])
            self.assertEqual(result['comparacao_sites']['divergencias_por_campo'],
                             {audit.SITE_FIELDS[position]: 1})

    def test_physical_identity_is_not_merged_by_name_or_shared_ip(self):
        row = list(self.aps[0])
        row[1] = '00:11:22:33:44:66'
        result = self.compare(aps=[row])
        self.assertEqual(result['comparacao_aps']['ausentes_no_banco'], 1)
        self.assertEqual(result['comparacao_aps']['fora_da_publicacao_preservados'], 1)
        self.assertFalse(result['conteudo_publicado_confere_com_sql'])

    def test_partial_publication_preserves_extra_sql_aps_and_bootstrap_clocks(self):
        extra = list(self.aps[0])
        extra[1], extra[11] = '00:11:22:33:44:66', None
        result = self.compare(aps=[*self.aps, extra])
        self.assertTrue(result['conteudo_publicado_confere_com_sql'])
        self.assertEqual(result['comparacao_aps']['fora_da_publicacao_preservados'], 1)
        self.assertEqual(result['aps_no_banco_sem_coleta_explicita'], 1)
        self.assertTrue(result['ausencia_na_publicacao_nao_significa_remocao'])

    def test_clocks_distinguish_older_newer_unknown_and_equal_conflict(self):
        for stamp, field in ((NOW - timedelta(seconds=1), 'publicacao_mais_nova'),
                             (NOW + timedelta(seconds=1), 'banco_mais_novo'),
                             (None, 'sem_horario_comparavel')):
            row = list(self.aps[0])
            row[11] = stamp
            result = self.compare(aps=[row])
            self.assertEqual(result['comparacao_aps'][field], 1)
            self.assertFalse(result['conteudo_publicado_confere_com_sql'])

    def test_missing_and_conflicting_markers_do_not_certify_content(self):
        for markers in ([], [(*self.markers[0][:3], '0' * 64)],
                        [(*self.markers[0][:2], NOW + timedelta(seconds=1), self.markers[0][3])]):
            result = self.compare(markers=markers)
            self.assertEqual(result['marcadores_pendentes_ou_divergentes'], 1)
            self.assertFalse(result['conteudo_publicado_confere_com_sql'])

    def test_controller_endpoint_divergence_and_missing_site_are_reported(self):
        result = self.compare(controllers=[(self.controllers[0][0], '192.0.2.2', 8443)])
        self.assertFalse(result['controladora_confere_com_publicacao'])
        self.assertFalse(result['conteudo_publicado_confere_com_sql'])
        result = self.compare(sites=[])
        self.assertEqual(result['aps_no_banco_sem_site'], 1)
        self.assertFalse(result['conteudo_publicado_confere_com_sql'])

    def test_unconfirmed_native_observation_is_not_invented_by_publication(self):
        native = deepcopy(self.native)
        native['aps'].append(dict(native['aps'][0], mac='00:11:22:33:44:66',
                                  coleta_status_confirmada=False, coletado_em=None))
        publication = prepare_ap_snapshot(native, REGIONS, NOW)
        self.assertEqual(len(publication.catalog.aps), 1)
        self.assertEqual(publication.digest, self.publication.digest)

    def test_duplicate_invalid_boolean_naive_time_and_bad_marker_are_rejected(self):
        for position, value in ((11, NOW.replace(tzinfo=None)), (12, 1), (9, True),
                                (10, -1), (1, 'invalid'), (4, 'invalid')):
            row = list(self.aps[0])
            row[position] = value
            with self.assertRaises((SnapshotError, ValueError)):
                self.compare(aps=[row])
        for changes in ({'aps': self.aps * 2}, {'sites': self.sites * 2},
                        {'controllers': self.controllers * 2}, {'markers': self.markers * 2},
                        {'markers': [(*self.markers[0][:3], 'invalid')]}):
            with self.assertRaises(SnapshotError):
                self.compare(**changes)

    def test_inspection_uses_one_read_only_transaction_and_four_bounded_selects(self):
        connection, cursor = MagicMock(), MagicMock()
        connection.cursor.return_value.__enter__.return_value = cursor
        cursor.fetchall.side_effect = [self.controllers, self.sites, self.aps, self.markers]
        with patch.object(audit, '_identity') as identity:
            result = audit.inspect_rows(connection, self.publication)
        identity.assert_called_once_with(cursor)
        statements = [call.args[0] for call in cursor.execute.call_args_list]
        self.assertEqual(statements[0], 'SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        self.assertIn("statement_timeout='5s'", statements[1])
        self.assertEqual(sum(sql.startswith('SELECT ') for sql in statements), 4)
        self.assertIn('host(ip)', statements[4])
        self.assertFalse(any(sql.startswith(('INSERT', 'UPDATE', 'DELETE', 'LOCK', 'CREATE')) for sql in statements))
        self.assertTrue(result['conteudo_publicado_confere_com_sql'])

    def test_cli_guards_runtime_before_loading_files_or_database(self):
        for machine, mode in (('OTHER', 'production'), ('RIGEL', 'hml'), ('RIGEL', 'prodution')):
            with patch.dict(os.environ, {'COMPUTERNAME': machine, 'SENTINEL_RUNTIME_MODE': mode}), \
                    patch.object(audit, 'load_ap_publication') as load, \
                    patch.object(audit, 'connect_collector') as connect, patch('sys.stdout', new_callable=io.StringIO):
                self.assertEqual(audit.main([]), 1)
            load.assert_not_called()
            connect.assert_not_called()

    def test_cli_reads_existing_artifact_without_modifying_files_or_sources(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'publication.json'
            path.write_bytes(self.publication.artifact)
            before = path.read_bytes()
            connection = MagicMock()
            with patch.dict(os.environ, {'COMPUTERNAME': 'RIGEL', 'SENTINEL_RUNTIME_MODE': 'production'}), \
                    patch.object(audit, 'connect_collector', return_value=connection) as connect, \
                    patch.object(audit, 'inspect_rows', return_value=self.compare()), \
                    patch('sys.stdout', new_callable=io.StringIO) as output:
                self.assertEqual(audit.main(['--publication', str(path)]), 0)
            connect.assert_called_once_with(read_only=True)
            self.assertEqual(path.read_bytes(), before)
            self.assertEqual(list(Path(folder).iterdir()), [path])
        result = json.loads(output.getvalue())
        self.assertFalse(result['coletor_executado'])
        self.assertFalse(result['controladora_consultada'])
        self.assertFalse(result['leitura_das_telas_alterada'])
        self.assertNotIn('PRIVATE', output.getvalue())

    def test_sql_error_is_sanitized_without_driver_message_or_credentials(self):
        with patch.dict(os.environ, {'COMPUTERNAME': 'RIGEL', 'SENTINEL_RUNTIME_MODE': 'production'}), \
                patch.object(audit, 'load_ap_publication', return_value=self.publication), \
                patch.object(audit, 'connect_collector', side_effect=RuntimeError('SECRET_PRIVATE 192.0.2.1')), \
                patch('sys.stdout', new_callable=io.StringIO) as output:
            self.assertEqual(audit.main([]), 1)
        self.assertNotIn('PRIVATE', output.getvalue())
        self.assertNotIn('192.0.2.1', output.getvalue())


if __name__ == '__main__':
    unittest.main()
