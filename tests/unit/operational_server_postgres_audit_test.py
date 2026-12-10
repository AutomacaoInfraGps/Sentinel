"""Inventory audit is aggregate-only, read-only and independent of connectivity freshness."""

from copy import deepcopy
from datetime import timedelta
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from scripts.database import audit_server_postgres as audit
from services.operational_server_postgres import prepare_server_snapshot
from tests.unit import operational_server_shadow_test as fixtures


class OperationalServerPostgresAuditTest(unittest.TestCase):
    def setUp(self):
        self.source = fixtures.payload()
        server = self.source['regionais']['REG_A']['servidores'][0]
        server.update(nome='PRIVATE_SERVER', modelo='PRIVATE_MODEL', funcao='PRIVATE_FUNCTION',
                      sistema_operacional='PRIVATE_OS', tipo_monitoramento='idrac', tempo_resposta=0)
        self.snapshot = prepare_server_snapshot(self.source)
        self.regions = [(*row, True) for row in self.snapshot.regionals]
        self.rows = [(*row, True) for row in self.snapshot.servers]
        self.marker = (self.snapshot.published_at, self.snapshot.digest)

    def compare(self, **changes):
        return audit.compare_rows(self.snapshot, changes.get('regions', self.regions),
                                  changes.get('rows', self.rows), changes.get('marker', self.marker))

    def changed(self, index, value):
        row = list(self.rows[0])
        row[index] = value
        return [tuple(row)]

    def test_exact_inventory_monitoring_and_observations_match_without_exporting_values(self):
        result = self.compare()
        self.assertTrue(result['cadastro_publicado_confere_com_sql'])
        self.assertTrue(result['conteudo_integral_confere'])
        self.assertEqual(result['linhas_integralmente_iguais'], 1)
        self.assertEqual(result['comparacao_observacoes']['iguais'], 1)
        for sensitive in ('PRIVATE', '192.0.2.1', 'srv1', 'idrac'):
            self.assertNotIn(sensitive, json.dumps(result))

    def test_every_inventory_field_is_compared_even_when_marker_and_counts_match(self):
        for index in audit.INVENTORY:
            if index in (0, 1):
                continue
            value = '192.0.2.2' if index == 4 else False if index == 9 else 'OTHER'
            result = self.compare(rows=self.changed(index, value))
            self.assertFalse(result['cadastro_publicado_confere_com_sql'])
            self.assertEqual(result['comparacao_cadastro_servidores']['divergencias_por_campo'],
                             {audit.COLUMNS[index]: 1})

    def test_more_recent_sql_observation_is_not_reported_as_an_inventory_change(self):
        row = list(self.rows[0])
        row[8], row[10], row[11] = 'offline', row[10] + timedelta(seconds=30), 17
        result = self.compare(rows=[tuple(row)])
        self.assertTrue(result['cadastro_publicado_confere_com_sql'])
        self.assertFalse(result['conteudo_integral_confere'])
        self.assertEqual(result['comparacao_observacoes']['banco_mais_novo'], 1)
        self.assertFalse(result['comparacao_cadastro_servidores']['divergencias_por_campo'])

    def test_newer_source_and_same_observation_conflict_are_distinguished(self):
        result = self.compare(rows=self.changed(10, self.rows[0][10] - timedelta(seconds=30)))
        self.assertEqual(result['comparacao_observacoes']['cadastro_mais_novo'], 1)
        result = self.compare(rows=self.changed(8, 'maintenance'))
        self.assertEqual(result['comparacao_observacoes']['conflito_na_mesma_observacao'], 1)
        self.assertEqual(result['comparacao_observacoes']['divergencias_por_campo'], {'status': 1})

    def test_unknown_clocks_active_and_monitoring_type_are_not_inferred(self):
        source = deepcopy(self.source)
        source['regionais']['REG_A']['servidores'][0].update(
            ultima_verificacao=None, ativo=None, tipo_monitoramento=None)
        snapshot = prepare_server_snapshot(source)
        result = audit.compare_rows(snapshot, self.regions, [(*snapshot.servers[0], True)],
                                    (snapshot.published_at, snapshot.digest))
        self.assertTrue(result['conteudo_integral_confere'])
        self.assertEqual(result['servidores_sem_tipo_monitoramento_no_cadastro'], 1)
        self.assertEqual(result['comparacao_observacoes']['sem_horario_comparavel'], 1)

    def test_missing_extra_and_historical_rows_are_separate_without_adopting_history(self):
        row = list(self.rows[0])
        row[1] = 'historic'
        row[-1] = False
        result = self.compare(rows=[*self.rows, tuple(row)])
        self.assertTrue(result['conteudo_integral_confere'])
        self.assertEqual(result['servidores_historicos_preservados'], 1)
        row[-1] = True
        result = self.compare(rows=[*self.rows, tuple(row)])
        self.assertFalse(result['cadastro_publicado_confere_com_sql'])
        self.assertEqual(result['comparacao_cadastro_servidores']['presentes_no_banco_fora_do_cadastro'], 1)
        result = self.compare(rows=[])
        self.assertEqual(result['comparacao_cadastro_servidores']['ausentes_no_banco'], 1)

    def test_regional_binding_and_regional_metadata_must_match(self):
        result = self.compare(regions=[('REG_A', 'DIFFERENT', True)])
        self.assertFalse(result['cadastro_regional_confere'])
        self.assertFalse(result['cadastro_publicado_confere_com_sql'])
        result = self.compare(rows=self.changed(0, 'REG_OTHER'))
        self.assertEqual(result['servidores_presentes_sem_regional_presente'], 1)
        self.assertEqual(result['comparacao_cadastro_servidores']['ausentes_no_banco'], 1)

    def test_native_regional_and_server_ids_are_not_matched_by_ip_or_name(self):
        result = self.compare(rows=self.changed(1, 'other_id'))
        self.assertEqual(result['comparacao_cadastro_servidores']['ausentes_no_banco'], 1)
        self.assertEqual(result['comparacao_cadastro_servidores']['presentes_no_banco_fora_do_cadastro'], 1)
        with self.assertRaises(audit.SnapshotError):
            self.compare(rows=[*self.rows, *self.changed(1, 'SRV1')])

    def test_missing_legacy_and_changed_markers_do_not_approve_the_current_projection(self):
        for marker in (None, (self.marker[0], self.snapshot.legacy_digest),
                       (self.marker[0], '0' * 64), (self.marker[0] + timedelta(seconds=1), self.marker[1])):
            result = self.compare(marker=marker)
            self.assertFalse(result['marcador_confere_com_cadastro'])
            self.assertFalse(result['cadastro_publicado_confere_com_sql'])
        self.assertTrue(self.compare(marker=(self.marker[0], self.snapshot.legacy_digest))[
            'marcador_compativel_com_projecao_anterior'])

    def test_invalid_fields_flags_timestamps_duplicates_and_markers_are_rejected(self):
        for index, value in ((9, 0), (11, False), (11, float('nan')), (11, -1), (10, self.marker[0].replace(tzinfo=None)),
                             (4, 'not-an-ip'), (12, True), (0, 'reg_a'), (13, 1)):
            with self.assertRaises((ValueError, audit.SnapshotError)):
                self.compare(rows=self.changed(index, value))
        with self.assertRaises(audit.SnapshotError):
            self.compare(regions=[*self.regions, *self.regions])
        with self.assertRaises(audit.SnapshotError):
            self.compare(marker=(self.marker[0], 'SECRET'))

    def test_empty_server_list_and_retained_regional_are_supported(self):
        source = deepcopy(self.source)
        source['regionais']['REG_A']['servidores'] = []
        snapshot = prepare_server_snapshot(source)
        result = audit.compare_rows(snapshot, [*self.regions, ('OLD_REGION', 'OLD', False)], [],
                                    (snapshot.published_at, snapshot.digest))
        self.assertTrue(result['conteudo_integral_confere'])
        self.assertEqual(result['servidores_no_cadastro'], 0)
        self.assertEqual(result['regionais_historicas_preservadas'], 1)

    def test_sql_is_bulk_repeatable_read_only_and_projects_no_credentials(self):
        connection, cursor = MagicMock(), MagicMock()
        connection.cursor.return_value.__enter__.return_value = cursor
        cursor.fetchone.side_effect = [('sentinel', 'sentinel_collector', 5433), self.marker]
        cursor.fetchall.side_effect = [self.regions, self.rows]
        result = audit.inspect_rows(connection, self.snapshot)
        self.assertTrue(result['conteudo_integral_confere'])
        queries = [call.args[0] for call in cursor.execute.call_args_list]
        self.assertEqual(queries[0], 'SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        self.assertTrue(all(query.startswith(('SELECT ', 'SET ')) for query in queries))
        self.assertIn('host(ip)', ' '.join(queries))
        self.assertNotIn('senha', ' '.join(queries))
        self.assertEqual(sum('FROM operacional.servidores' in query for query in queries), 1)
        connection.commit.assert_not_called()

    def test_wrong_host_and_hml_are_blocked_before_source_or_database_access(self):
        for host, mode in (('DEV', 'production'), ('RIGEL', 'hml')):
            with patch.dict(os.environ, {'COMPUTERNAME': host, 'SENTINEL_RUNTIME_MODE': mode}), \
                    patch.object(Path, 'read_bytes') as read, patch.object(audit, 'connect_collector') as connect, \
                    patch('sys.stdout', new_callable=io.StringIO):
                self.assertEqual(audit.main([]), 1)
            read.assert_not_called()
            connect.assert_not_called()

    def test_cli_reads_only_and_sanitizes_failures_without_modifying_source(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'source.json'
            raw = json.dumps(self.source).encode('utf-8-sig')
            source.write_bytes(raw)
            with patch.dict(os.environ, {'COMPUTERNAME': 'RIGEL', 'SENTINEL_RUNTIME_MODE': 'production'}), \
                    patch.object(audit, 'connect_collector') as connect, \
                    patch.object(audit, 'inspect_rows', return_value=self.compare()) as inspect, \
                    patch('sys.stdout', new_callable=io.StringIO) as output:
                self.assertEqual(audit.main(['--source', str(source)]), 0)
                connect.assert_called_once_with(read_only=True)
                self.assertEqual(inspect.call_args.args[1], self.snapshot)
                for sensitive in ('PRIVATE', '192.0.2.1', 'srv1', 'idrac'):
                    self.assertNotIn(sensitive, output.getvalue())
                connect.reset_mock()
                inspect.side_effect = RuntimeError('PRIVATE_PASSWORD')
                output.truncate(0)
                output.seek(0)
                self.assertEqual(audit.main(['--source', str(source)]), 1)
                self.assertNotIn('PRIVATE_PASSWORD', output.getvalue())
            self.assertEqual(source.read_bytes(), raw)
            self.assertEqual(list(Path(directory).iterdir()), [source])


if __name__ == '__main__':
    unittest.main()
