"""Actual map/neural response paths isolated from Flask startup and all collectors."""

from copy import deepcopy
from datetime import datetime, timedelta
from io import BytesIO
import io
import json
from pathlib import Path
import types
import unittest
from unittest.mock import MagicMock, patch

from openpyxl import load_workbook

from fluxo_neural import build_neural_flow_payload, build_neural_export_rows, build_neural_xlsx
from regional_access import filter_map_payload
from scripts.database import audit_fortimanager_vpn_reader as audit
from services import fortimanager_vpn_reader as reader
from tests.unit import fortimanager_vpn_reader_test as reader_tests
from tests.unit.vpn_manager_only_test import load_function


class VPNMapReaderTest(unittest.TestCase):
    enable = reader_tests.FortiManagerVPNReaderTest.enable
    load = reader_tests.FortiManagerVPNReaderTest.load

    def setUp(self):
        reader_tests.FortiManagerVPNReaderTest.setUp(self)
        self.scope = {'allowed': {'REG_A', 'REG_B'}, 'corporate': True, 'full_view': True}
        self.namespace = {
            '_MAPA_REGIONAL_ESTADOS': {},
            '_current_user_groups': lambda: ['synthetic'],
            '_available_regional_codes': lambda: ['REG_A', 'REG_B'],
            'filter_map_payload': filter_map_payload,
            'fortimanager_vpn_reader': reader,
            '_mapa_projetar_switches_leitura': lambda payload, **kwargs: False,
            '_mapa_projetar_links_leitura': lambda payload, **kwargs: False,
            '_mapa_projetar_firewalls_leitura': lambda payload, **kwargs: None,
            '_mapa_projetar_antenas_leitura': lambda payload, **kwargs: None,
        }
        for name in ('_mapa_criar_regional', '_mapa_adicionar_alerta',
                     '_mapa_recalcular_regionais', '_mapa_filtrar_payload_leitura'):
            load_function(name, self.namespace)
        self.recalculate = self.namespace['_mapa_recalcular_regionais']
        self.project = self.namespace['_mapa_filtrar_payload_leitura']
        scope = patch('regional_access.access_scope', side_effect=lambda *args: self.scope)
        scope.start()
        self.addCleanup(scope.stop)

    def payload(self, records=None):
        regional = self.namespace['_mapa_criar_regional']('REG_A')
        regional['vpns'] = deepcopy([self.record] if records is None else records)
        regional['links'] = [{'nome': 'WAN', 'status': 'online'}]
        regional['ultima_atualizacao_mapa'] = 'legacy-regional-time'
        self.recalculate({'REG_A': regional})
        return {
            'regionais': [regional], 'unmapped': {'vpns': [], 'switches': []},
            'cache_status': 'stale_refreshing', 'cache_idade_segundos': 600,
            'cache_atualizado_em': 'legacy-cache-time', 'fontes': {'atualizado_em': 'legacy-source-time'},
        }

    def older_record(self, **changes):
        return dict(self.record, coletado_em=(self.now - timedelta(hours=1)).isoformat(),
                    status='offline', **changes)

    def test_equal_evidence_is_counted_without_changing_response_or_recalculating(self):
        self.load()
        payload = self.payload()
        expected = filter_map_payload(payload, [], [])
        with patch.object(reader, 'fetch_snapshot') as fetch, \
                patch.dict(self.namespace, {'_mapa_recalcular_regionais': MagicMock()}) as namespace:
            self.assertEqual(self.project(payload), expected)
            namespace['_mapa_recalcular_regionais'].assert_not_called()
        fetch.assert_not_called()
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['mapa']['fontes']['postgresql'], 1)

    def test_newer_sql_updates_only_response_and_recalculates_existing_alert_rules(self):
        self.load()
        payload = self.payload([self.older_record()])
        original = deepcopy(payload)
        self.assertEqual(payload['regionais'][0]['status'], 'alto')
        result = self.project(payload)
        self.assertEqual(payload, original)
        self.assertEqual(result['regionais'][0]['vpns'][0]['status'], self.record['status'])
        self.assertEqual(result['regionais'][0]['totais']['vpns_online'], 1)
        self.assertEqual(result['resumo']['vpns_offline'], 0)
        self.assertEqual(result['regionais'][0]['status'], 'ok')
        self.assertEqual(result['regionais'][0]['alertas'], [])
        self.assertEqual(result['regionais'][0]['links'], original['regionais'][0]['links'])
        for field in ('cache_status', 'cache_idade_segundos', 'cache_atualizado_em', 'fontes'):
            self.assertEqual(result[field], original[field])
        self.assertEqual(result['regionais'][0]['ultima_atualizacao_mapa'], 'legacy-regional-time')

    def test_parent_binding_is_used_only_for_lookup_without_adding_record_fields(self):
        self.load()
        record = self.older_record()
        record.pop('regional')
        result = self.project(self.payload([record]))
        projected = result['regionais'][0]['vpns'][0]
        self.assertEqual(projected['status'], self.record['status'])
        self.assertNotIn('regional', projected)

    def test_conflicting_parent_binding_is_never_reassigned_or_projected(self):
        self.load()
        record = self.older_record(regional='REG_B')
        with patch.object(reader, '_batch_snapshot') as snapshot:
            result = self.project(self.payload([record]))
        snapshot.assert_not_called()
        self.assertEqual(result['regionais'][0]['vpns'], [record])

    def test_scope_is_applied_before_lookup_and_unmapped_is_not_exposed(self):
        self.load()
        self.scope = {'allowed': {'REG_B'}, 'corporate': False, 'full_view': False}
        payload = self.payload()
        payload['unmapped']['vpns'] = [dict(self.record, regional='SEM_REGIONAL')]
        with patch.object(reader, '_batch_snapshot') as snapshot:
            result = self.project(payload)
        snapshot.assert_not_called()
        self.assertEqual(result['regionais'], [])
        self.assertEqual(result['unmapped']['vpns'], [])

    def test_parent_maintenance_and_inactive_states_are_preserved(self):
        self.load()
        for changes in ({'em_manutencao': True}, {'ativo': False}, {'status': 'maintenance'}, {'status': 'inativo'}):
            payload = self.payload([self.older_record()])
            payload['regionais'][0].update(changes)
            with self.subTest(changes=changes), patch.object(reader, '_batch_snapshot') as snapshot:
                result = self.project(payload)
            snapshot.assert_not_called()
            self.assertEqual(result, filter_map_payload(payload, [], []))

    def test_newer_local_and_protected_tunnel_statuses_stay_local(self):
        self.load()
        for changes in ({'coletado_em': self.now.isoformat(), 'status': 'offline'},
                        {'status': 'maintenance'}, {'status': 'inativo'}, {'ativo': False},
                        {'em_manutencao': True}, {'vpn_source': 'fortigate_ssh'}):
            record = dict(self.record, **changes)
            payload = self.payload([record])
            self.assertEqual(self.project(payload), filter_map_payload(payload, [], []))

    def test_disabled_or_failed_reader_keeps_response_without_sql_or_config_io(self):
        for loaded in (False, True):
            if loaded:
                self.load()
                with patch.object(reader, 'fetch_snapshot', side_effect=RuntimeError('PRIVATE')):
                    self.assertFalse(reader.refresh())
            with patch.object(reader, 'enabled') as enabled, patch.object(reader, 'fetch_snapshot') as fetch:
                payload = self.payload([self.older_record()])
                self.assertEqual(self.project(payload), filter_map_payload(payload, [], []))
            enabled.assert_not_called()
            fetch.assert_not_called()

    def test_one_snapshot_per_map_batch_and_no_db_calls(self):
        self.load()
        with patch.object(reader, 'enabled', return_value=True) as enabled, \
                patch.object(reader, 'fetch_snapshot') as fetch:
            self.project(self.payload([deepcopy(self.record) for _ in range(169)]))
        enabled.assert_called_once_with()
        fetch.assert_not_called()

    def test_interface_updates_keep_custom_descriptions_and_refresh_derived_descriptions(self):
        self.load()
        for description in ('old-interface', 'custom-description'):
            record = self.older_record(interface='old-interface', descricao=description)
            projected = self.project(self.payload([record]))['regionais'][0]['vpns'][0]
            self.assertEqual(projected['descricao'], '' if description == 'old-interface' else description)

    def test_unbound_rows_remain_unbound_and_scoped(self):
        self.load()
        unbound = deepcopy(next(item for item in self.snapshot.values() if item['regional'] == 'SEM_REGIONAL'))
        payload = self.payload([])
        payload['unmapped']['vpns'] = [unbound]
        result = self.project(payload)
        self.assertEqual(result['unmapped']['vpns'], [unbound])
        self.assertEqual(result['regionais'][0]['vpns'], [])

    def route(self, cached, *, age=0, refresh=False, fail_refresh=False):
        collect = MagicMock()
        start = MagicMock(return_value=True)
        if fail_refresh:
            start.side_effect = RuntimeError('synthetic')
        built = self.payload([self.older_record()])
        save = MagicMock(side_effect=deepcopy)
        function = load_function('api_mapa_dados', {
            'request': types.SimpleNamespace(args={'refresh': '1'} if refresh else {}),
            '_mapa_carregar_cache': lambda: (deepcopy(cached), age),
            '_mapa_cache_esta_fresco': lambda value: value <= 300,
            '_mapa_iniciar_refresh_background': start,
            '_mapa_sincronizar_manutencoes_payload': MagicMock(),
            '_mapa_atualizar_fontes_operacionais': collect,
            '_montar_dados_mapa_monitoramento': lambda: deepcopy(built),
            '_mapa_salvar_cache': save,
            '_mapa_filtrar_payload_leitura': self.project,
            'jsonify': lambda value: value,
            'current_app': types.SimpleNamespace(logger=MagicMock()),
        })
        return function(), collect, start, save, built

    def test_every_cached_map_response_projects_without_changing_collection_schedule(self):
        self.load()
        for age, refresh, fail, expected_status in (
            (0, False, False, 'fresh'), (600, False, False, 'refreshing'),
            (0, True, False, 'refreshing'), (600, False, True, 'stale_error'),
        ):
            with self.subTest(status=expected_status):
                result, collect, start, save, _ = self.route(
                    self.payload([self.older_record()]), age=age, refresh=refresh, fail_refresh=fail,
                )
                self.assertEqual(result['cache_status'], expected_status)
                self.assertEqual(result['regionais'][0]['vpns'][0]['status'], self.record['status'])
                collect.assert_not_called()
                save.assert_not_called()
                self.assertEqual(start.call_count, int(refresh or age > 300))

    def test_initial_map_build_is_saved_before_read_projection(self):
        self.load()
        result, collect, start, save, built = self.route(None)
        collect.assert_called_once_with()
        start.assert_not_called()
        save.assert_called_once_with(built)
        self.assertEqual(save.call_args.args[0]['regionais'][0]['vpns'][0]['status'], 'offline')
        self.assertEqual(result['regionais'][0]['vpns'][0]['status'], self.record['status'])

    def neural_payload(self, *, surface='fluxo_neural', age=0):
        payload = self.payload([self.older_record()])
        start = MagicMock()
        save = MagicMock(side_effect=AssertionError('Existing cache must not be written'))
        function = load_function('_fluxo_neural_payload_atual', {
            '_mapa_carregar_cache': lambda: (deepcopy(payload), age),
            '_mapa_cache_esta_fresco': lambda value: value <= 300,
            '_mapa_iniciar_refresh_background': start,
            '_mapa_sincronizar_manutencoes_payload': MagicMock(),
            '_mapa_salvar_cache': save,
            'PROJECT_ROOT': reader.CONFIG_PATH.parent,
            '_MAPA_CACHE_FILE': reader.CONFIG_PATH.parent / 'absent-cache.json',
            '_filtrar_antenas_unifi_ocultas': lambda value: value,
            'load_data': lambda name: {},
            '_mapa_encontrar_regional_unifi': MagicMock(),
            'overlay_wifi_networks': lambda *args: {},
            '_mapa_filtrar_payload_leitura': self.project,
            'build_neural_flow_payload': build_neural_flow_payload,
        })
        result = function(audit_surface=surface)
        self.assertEqual(start.call_count, int(age > 300))
        save.assert_not_called()
        return result

    def test_neural_flow_and_real_xlsx_use_same_scoped_projection_without_secrets(self):
        self.load()
        for surface in ('fluxo_neural', 'exportacao_fluxo_neural'):
            with self.subTest(surface=surface):
                payload = self.neural_payload(surface=surface, age=600)
                vpn = next(item for item in payload['dispositivos'] if item['tipo'] == 'vpns')
                self.assertIn({'rotulo': 'Status', 'valor': self.record['status']}, vpn['detalhes'])
                rows = build_neural_export_rows(payload, device_type='vpns')
                workbook = load_workbook(BytesIO(build_neural_xlsx(rows)))
                self.assertEqual(workbook.active.max_row, 2)
                self.assertNotIn('device_namespace', repr(rows))
                self.assertNotIn('vpn_source', repr(rows))
                self.assertNotIn('senha', repr(rows))
                workbook.close()
        observed = reader.read_audit_snapshot()['por_superficie']
        self.assertEqual(observed['fluxo_neural']['fontes']['postgresql'], 1)
        self.assertEqual(observed['exportacao_fluxo_neural']['fontes']['postgresql'], 1)

    def test_export_endpoint_selects_export_surface_and_preserves_filters(self):
        observed = MagicMock(return_value={})
        build_rows = MagicMock(return_value=[])
        response = types.SimpleNamespace(headers={})
        endpoint = load_function('api_fluxo_neural_exportar_xlsx', {
            'request': types.SimpleNamespace(args={'regional': 'REG_A', 'tipo': 'vpns', 'busca': 'TEST'}),
            '_fluxo_neural_payload_atual': observed,
            'build_neural_export_rows': build_rows,
            'build_neural_xlsx': lambda rows: b'fake-xlsx',
            'BytesIO': BytesIO, 'datetime': datetime,
            'send_file': lambda *args, **kwargs: response,
            'current_app': types.SimpleNamespace(logger=MagicMock()),
            'jsonify': lambda value: value,
        })
        self.assertIs(endpoint(), response)
        observed.assert_called_once_with(audit_surface='exportacao_fluxo_neural')
        build_rows.assert_called_once_with({}, regional_id='REG_A', device_type='vpns', query='TEST')
        self.assertEqual(response.headers['Cache-Control'], 'no-store, max-age=0')

    def test_audit_reads_all_map_surfaces_without_querying_sql(self):
        self.load()
        for surface in ('mapa', 'fluxo_neural', 'exportacao_fluxo_neural'):
            self.project(self.payload(), audit_surface=surface)
        reader._publish_status('leitura_preparada', 2)
        with patch.object(audit, 'datetime', wraps=datetime) as clock, \
                patch.object(reader, 'fetch_snapshot') as fetch, \
                patch('sys.stdout', new_callable=io.StringIO) as output:
            clock.now.return_value = self.now
            self.assertEqual(audit.main([]), 0)
        fetch.assert_not_called()
        result = json.loads(output.getvalue())
        self.assertTrue(result['telemetria_disponivel'])
        for surface in ('mapa', 'fluxo_neural', 'exportacao_fluxo_neural'):
            self.assertEqual(result['leituras_observadas']['por_superficie'][surface]['fontes']['postgresql'], 1)


if __name__ == '__main__':
    unittest.main()
