"""Detailed configured-WLAN audit is aggregate-only and cannot collect or write."""

from copy import deepcopy
from datetime import timedelta
import io
import json
import os
import unittest
from unittest.mock import MagicMock, patch

from scripts.database import audit_wlan_postgres as audit
from services.operational_wlan_postgres import prepare_wlan_snapshot, _row_digest
from tests.unit import operational_wlan_shadow_test as fixtures


class OperationalWlanPostgresAuditTest(unittest.TestCase):
    def setUp(self):
        self.publication = fixtures.snapshot()
        self.controllers = [self.publication.catalog.controller]
        self.sites = [(self.controllers[0][0], *row[:4], fixtures.NOW)
                      for row in self.publication.catalog.sites]
        self.rows = list(self.publication.catalog.rows)
        self.markers = [(*row[:3], row[7], _row_digest(self.publication, row)) for row in self.rows]

    def report(self, **changes):
        return audit.compare_rows(self.publication, changes.get('controllers', self.controllers),
                                  changes.get('sites', self.sites), changes.get('rows', self.rows),
                                  changes.get('markers', self.markers))

    def test_exact_match_is_aggregate_and_does_not_mutate_sources(self):
        before = deepcopy((self.controllers, self.sites, self.rows, self.markers))
        report = self.report()
        self.assertTrue(report['conteudo_publicado_confere_com_sql'])
        self.assertEqual(report['comparacao_wlans']['linhas_integralmente_iguais'], 1)
        self.assertEqual(report['marcadores_conferidos_com_publicacao'], 1)
        self.assertEqual((self.controllers, self.sites, self.rows, self.markers), before)
        for sensitive in ('PRIVATE', 'SSID', 'site1', 'wlan1', 'net1', '192.0.2.1'):
            self.assertNotIn(sensitive, json.dumps(report))
        self.assertFalse(report['publicacao_e_banco_capturados_atomicamente'])

    def test_every_configuration_field_is_compared_including_nullable_active(self):
        for index, replacement in ((3, 'OTHER'), (4, 'net2'), (5, False), (5, None),
                                   (6, ['6g']), (7, fixtures.NOW + timedelta(seconds=1))):
            row = list(self.rows[0])
            row[index] = replacement
            report = self.report(rows=[row])
            self.assertFalse(report['conteudo_publicado_confere_com_sql'])
            self.assertEqual(report['comparacao_wlans']['divergencias_por_campo'], {audit.COLUMNS[index]: 1})

    def test_clock_direction_and_same_attempt_conflict_are_distinct(self):
        for shift, key in ((-1, 'publicacao_mais_nova'), (1, 'banco_mais_novo')):
            row = list(self.rows[0])
            row[7] += timedelta(seconds=shift)
            self.assertEqual(self.report(rows=[row])['comparacao_wlans'][key], 1)
        row = list(self.rows[0])
        row[5] = False
        self.assertEqual(self.report(rows=[row])['comparacao_wlans']['conflito_na_mesma_coleta'], 1)
        row[7] = None
        report = self.report(rows=[row])
        self.assertEqual(report['comparacao_wlans']['sem_horario_comparavel'], 1)
        self.assertEqual(report['wlans_no_banco_sem_coleta_explicita'], 1)

    def test_sql_band_array_matches_native_tuple_without_discarding_order_or_duplicates(self):
        row = list(self.rows[0])
        row[6] = list(row[6])
        self.assertTrue(self.report(rows=[row])['conteudo_publicado_confere_com_sql'])
        row[6].reverse()
        self.assertFalse(self.report(rows=[row])['conteudo_publicado_confere_com_sql'])
        row[6] = ['2g', '2g']
        with self.assertRaises(ValueError):
            self.report(rows=[row])

    def test_missing_and_retained_rows_are_not_inferred_deletions(self):
        extra = list(self.rows[0])
        extra[2] = 'retained'
        report = self.report(rows=[*self.rows, extra])
        self.assertTrue(report['conteudo_publicado_confere_com_sql'])
        self.assertEqual(report['comparacao_wlans']['fora_da_publicacao_preservadas'], 1)
        self.assertTrue(report['ausencia_na_publicacao_nao_significa_remocao'])
        self.assertEqual(self.report(rows=[])['comparacao_wlans']['ausentes_no_banco'], 1)

    def test_same_ssid_on_distinct_native_ids_is_not_merged(self):
        native = fixtures.payload()
        native['sites'][0]['wlans_configuradas'].append(
            dict(native['sites'][0]['wlans_configuradas'][0], wlan_id='wlan2'))
        self.publication = prepare_wlan_snapshot(native, fixtures.REGIONS, fixtures.NOW)
        self.rows = list(self.publication.catalog.rows)
        self.markers = [(*row[:3], row[7], _row_digest(self.publication, row)) for row in self.rows]
        report = self.report()
        self.assertEqual(report['wlans_na_publicacao_confirmada'], 2)
        self.assertTrue(report['conteudo_publicado_confere_com_sql'])

    def test_same_wlan_id_on_other_site_is_distinct_and_ssid_whitespace_is_not_normalized(self):
        native = fixtures.payload()
        site = deepcopy(native['sites'][0])
        site['id'] = 'site2'
        site['wlans_configuradas'][0]['nome'] = ' SSID_PRIVATE '
        native['sites'].append(site)
        self.publication = prepare_wlan_snapshot(native, fixtures.REGIONS, fixtures.NOW)
        self.rows = list(self.publication.catalog.rows)
        self.sites = [(self.controllers[0][0], *row[:4], fixtures.NOW) for row in self.publication.catalog.sites]
        self.markers = [(*row[:3], row[7], _row_digest(self.publication, row)) for row in self.rows]
        self.assertTrue(self.report()['conteudo_publicado_confere_com_sql'])
        self.assertEqual(self.report()['comparacao_wlans']['linhas_integralmente_iguais'], 2)
        row = list(self.rows[1])
        row[3] = row[3].strip()
        self.assertFalse(self.report(rows=[self.rows[0], row])['conteudo_publicado_confere_com_sql'])

    def test_parent_ap_clock_is_not_wlan_clock_but_bindings_and_controller_must_match(self):
        site = list(self.sites[0])
        site[5] += timedelta(hours=1)
        self.assertTrue(self.report(sites=[site])['conteudo_publicado_confere_com_sql'])
        for index, replacement in ((2, 'OTHER'), (3, None), (4, 'nao_encontrado')):
            site = list(self.sites[0])
            site[index] = replacement
            report = self.report(sites=[site])
            self.assertFalse(report['conteudo_publicado_confere_com_sql'])
            self.assertEqual(report['sites_publicados_com_cadastro_ou_vinculo_divergente'], 1)
        self.assertFalse(self.report(controllers=[])['controladora_confere_com_publicacao'])
        self.assertEqual(self.report(sites=[])['wlans_no_banco_sem_site'], 1)

    def test_confirmed_empty_site_is_checked_without_treating_its_retained_wlans_as_removal(self):
        native = fixtures.payload()
        empty = deepcopy(native['sites'][0])
        empty.update(id='empty_site', wlans_configuradas=[])
        native['sites'].append(empty)
        self.publication = prepare_wlan_snapshot(native, fixtures.REGIONS, fixtures.NOW)
        self.sites.append((self.controllers[0][0], 'empty_site', 'V021_BAHIA', 'REG_BAHIA',
                           self.publication.catalog.sites[0][3], fixtures.NOW))
        self.markers = [(*row[:3], row[7], _row_digest(self.publication, row)) for row in self.rows]
        self.assertEqual(self.report()['sites_com_lista_wlan_confirmada_vazia'], 1)
        self.assertTrue(self.report()['conteudo_publicado_confere_com_sql'])
        self.assertFalse(self.report(sites=self.sites[:1])['conteudo_publicado_confere_com_sql'])

    def test_all_markers_require_matching_clock_and_digest(self):
        for marker in ([], [(*self.markers[0][:3], fixtures.NOW, '0' * 64)],
                       [(*self.markers[0][:3], fixtures.NOW + timedelta(seconds=1), self.markers[0][4])]):
            self.assertEqual(self.report(markers=marker)['marcadores_pendentes_ou_divergentes'], 1)
            self.assertFalse(self.report(markers=marker)['conteudo_publicado_confere_com_sql'])

    def test_duplicate_invalid_types_origins_and_naive_clocks_are_rejected_even_in_extras(self):
        with self.assertRaises(ValueError):
            self.report(rows=[*self.rows, *self.rows])
        with self.assertRaises(ValueError):
            self.report(markers=[*self.markers, *self.markers])
        for index, bad in ((1, ''), (2, True), (3, ''), (5, 1), (6, '2g'), (6, ['']),
                           (7, fixtures.NOW.replace(tzinfo=None)), (8, 'runtime_ap')):
            row = list(self.rows[0])
            row[2] = 'extra'
            row[index] = bad
            with self.subTest(index=index), self.assertRaises(ValueError):
                self.report(rows=[*self.rows, row])

    def test_inspection_uses_single_readonly_transaction_and_four_bulk_queries(self):
        connection, cursor = fixtures.connection([])
        cursor.fetchall.side_effect = [self.controllers, self.sites, self.rows, self.markers]
        self.assertTrue(audit.inspect_rows(connection, self.publication)['conteudo_publicado_confere_com_sql'])
        statements = [call.args[0] for call in cursor.execute.call_args_list]
        self.assertIn('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY', statements)
        self.assertEqual(sum('FROM operacional.' in statement for statement in statements), 4)
        self.assertFalse(any(statement.startswith(('INSERT', 'UPDATE', 'DELETE', 'LOCK', 'CREATE'))
                             for statement in statements))
        connection.commit.assert_not_called()

    def test_cli_guard_blocks_files_and_sql_outside_rigel_production(self):
        for host, mode in (('DEV', 'production'), ('RIGEL', 'hml')):
            with patch.dict(os.environ, {'COMPUTERNAME': host, 'SENTINEL_RUNTIME_MODE': mode}), \
                    patch.object(audit, 'load_wlan_publication') as load, \
                    patch.object(audit, 'connect_collector') as connect, patch('sys.stdout', new_callable=io.StringIO):
                self.assertEqual(audit.main([]), 1)
            load.assert_not_called()
            connect.assert_not_called()

    def test_cli_success_and_errors_do_not_export_names_ips_or_exceptions(self):
        for failure in (False, True):
            with patch.dict(os.environ, {'COMPUTERNAME': 'RIGEL', 'SENTINEL_RUNTIME_MODE': 'production'}), \
                    patch.object(audit, 'load_wlan_publication', return_value=self.publication), \
                    patch.object(audit, 'connect_collector') as connect, \
                    patch.object(audit, 'inspect_rows', return_value=self.report()) as inspect, \
                    patch('sys.stdout', new_callable=io.StringIO) as output:
                if failure:
                    inspect.side_effect = RuntimeError('SECRET_PRIVATE 192.0.2.1')
                self.assertEqual(audit.main([]), int(failure))
                connect.assert_called_once_with(read_only=True)
            report = json.loads(output.getvalue())
            self.assertTrue(report['postgresql_acessado'])
            self.assertFalse(report['arquivos_modificados'])
            self.assertNotIn('PRIVATE', output.getvalue())
            self.assertNotIn('192.0.2.1', output.getvalue())


if __name__ == '__main__':
    unittest.main()
