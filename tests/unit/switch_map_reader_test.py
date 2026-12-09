"""Real map/neural/export paths use scoped switch memory evidence without cache writes."""

from copy import deepcopy
from datetime import datetime
from io import BytesIO
import importlib.util
import io
import json
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import MagicMock, patch

from openpyxl import load_workbook

from fluxo_neural import build_neural_flow_payload, build_neural_export_rows, build_neural_xlsx
from services import switch_reader as reader
from scripts.database import audit_switch_reader as audit
from tests.unit import switch_reader_test as fixtures
from tests.unit.vpn_manager_only_test import load_function


ROOT = Path(__file__).resolve().parents[2]


class SwitchMapReaderTest(unittest.TestCase):
    enable = fixtures.SwitchReaderTest.enable
    load = fixtures.SwitchReaderTest.load

    def setUp(self):
        fixtures.SwitchReaderTest.setUp(self)
        spec = importlib.util.spec_from_file_location('_switch_map_scope', ROOT / 'regional_access.py')
        self.access = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {'config': types.SimpleNamespace(PROJECT_ROOT=self.config.parent)}):
            spec.loader.exec_module(self.access)
        self.scope = {'allowed': {'REG_TLSV_POA', 'REG_OTHER'}, 'corporate': True, 'full_view': True}
        scope = patch.object(self.access, 'access_scope', side_effect=lambda *args: self.scope)
        scope.start()
        self.addCleanup(scope.stop)
        self.namespace = {
            '_MAPA_REGIONAL_ESTADOS': {}, '_current_user_groups': lambda: ['synthetic'],
            '_available_regional_codes': lambda: ['REG_TLSV_POA', 'REG_OTHER'],
            'filter_map_payload': self.access.filter_map_payload, 'switch_reader': reader,
            '_mapa_projetar_links_leitura': lambda payload, **kwargs: False,
            '_mapa_projetar_firewalls_leitura': lambda payload, **kwargs: None,
            '_mapa_projetar_antenas_leitura': lambda payload, **kwargs: None,
            'fortimanager_vpn_reader': types.SimpleNamespace(
                project_records=lambda records, **kwargs: [dict(record) for record in records]),
        }
        for name in ('_mapa_criar_regional', '_mapa_adicionar_alerta', '_mapa_recalcular_regionais',
                     '_mapa_projetar_switches_leitura', '_mapa_filtrar_payload_leitura'):
            load_function(name, self.namespace)
        self.recalculate = self.namespace['_mapa_recalcular_regionais']
        self.project = self.namespace['_mapa_filtrar_payload_leitura']

    def payload(self, records=None):
        regional = self.namespace['_mapa_criar_regional']('REG_TLSV_POA')
        regional['switches'] = deepcopy([self.record] if records is None else records)
        regional['links'] = [{'nome': 'WAN', 'status': 'online'}]
        regional['ultima_atualizacao_mapa'] = 'original-regional-time'
        self.recalculate({'REG_TLSV_POA': regional})
        return {
            'regionais': [regional], 'unmapped': {'switches': [], 'vpns': []},
            'cache_status': 'stale_refreshing', 'cache_idade_segundos': 600,
            'cache_atualizado_em': 'original-cache-time', 'fontes': {'atualizado_em': 'original-source-time'},
        }

    def older(self, **changes):
        return dict(self.record, **{'status': 'offline', 'ultima_verificacao': '2026-11-16T10:00:00', **changes})

    def test_equal_evidence_is_counted_without_recalculating_or_changing_payload(self):
        self.load()
        payload = self.payload()
        with patch.object(reader, 'fetch_snapshot') as fetch, \
                patch.dict(self.namespace, {'_mapa_recalcular_regionais': MagicMock()}) as namespace:
            self.assertEqual(self.project(payload), self.access.filter_map_payload(payload, [], []))
            namespace['_mapa_recalcular_regionais'].assert_not_called()
        fetch.assert_not_called()
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['mapa']['fontes']['postgresql'], 1)

    def test_newer_sql_changes_only_response_evidence_and_existing_totals(self):
        self.load()
        record = self.older(modelo='manual', firmware_version='local', local='rack', is_core=True,
                            descricao='custom-description', credential_ref='PRIVATE')
        payload = self.payload([record])
        before = deepcopy(payload)
        result = self.project(payload)
        self.assertEqual(payload, before)
        projected = result['regionais'][0]['switches'][0]
        self.assertEqual(projected['status'], self.record['status'])
        self.assertEqual(projected['ultima_verificacao'], self.record['ultima_verificacao'])
        self.assertEqual(result['resumo']['switches_offline'], 0)
        self.assertEqual(result['resumo']['switches_warning'], 1)
        self.assertEqual(result['regionais'][0]['totais']['switches_warning'], 1)
        for field in ('modelo', 'firmware_version', 'local', 'is_core', 'descricao'):
            self.assertEqual(projected[field], record[field])
        self.assertEqual(result['regionais'][0]['links'], before['regionais'][0]['links'])
        for field in ('cache_status', 'cache_idade_segundos', 'cache_atualizado_em', 'fontes'):
            self.assertEqual(result[field], before[field])
        self.assertEqual(result['regionais'][0]['ultima_atualizacao_mapa'], 'original-regional-time')

    def test_parent_code_is_verified_without_adding_binding_fields(self):
        self.load()
        for binding in ('raw', 'canonical', 'missing'):
            record = self.older()
            if binding == 'canonical':
                record['regional'] = 'REG_TLSV_POA'
            if binding == 'missing':
                record.pop('regional')
            with self.subTest(binding=binding):
                projected = self.project(self.payload([record]))['regionais'][0]['switches'][0]
                self.assertEqual(projected['status'], self.record['status'])
                self.assertEqual('regional' in projected, 'regional' in record)
                if 'regional' in record:
                    self.assertEqual(projected['regional'], record['regional'])

    def test_conflicting_parent_raw_hint_identity_and_address_stay_local(self):
        self.load()
        for changes in ({'regional': 'REG_OTHER'}, {'regional_zabbix': 'OTHER'},
                        {'hostid': '999'}, {'ip': '192.0.2.99'}):
            payload = self.payload([self.older(**changes)])
            with self.subTest(changes=changes):
                self.assertEqual(self.project(payload), self.access.filter_map_payload(payload, [], []))

    def test_permission_filter_runs_before_reader_and_keeps_unmapped_restricted(self):
        self.load()
        self.scope = {'allowed': {'REG_OTHER'}, 'corporate': False, 'full_view': False}
        payload = self.payload()
        payload['unmapped']['switches'] = [dict(self.record, regional='UNBOUND')]
        with patch.object(reader, '_batch_snapshot') as snapshot:
            result = self.project(payload)
        snapshot.assert_not_called()
        self.assertEqual(result['regionais'], [])
        self.assertEqual(result['unmapped']['switches'], [])

    def test_parent_maintenance_and_inactive_regions_never_consult_switch_memory(self):
        self.load()
        for changes in ({'em_manutencao': True}, {'ativo': False}, {'status': 'maintenance'}, {'status': 'inativo'}):
            payload = self.payload([self.older()])
            payload['regionais'][0].update(changes)
            with self.subTest(changes=changes), patch.object(reader, '_batch_snapshot') as snapshot:
                self.assertEqual(self.project(payload), self.access.filter_map_payload(payload, [], []))
            snapshot.assert_not_called()

    def test_newer_local_device_maintenance_and_diagnostics_are_preserved(self):
        self.load()
        for changes in ({'ultima_verificacao': self.now.isoformat()}, {'status': 'maintenance'},
                        {'status': 'inativo'}, {'em_manutencao': True}, {'ativo': False},
                        {'status_reason': 'local-evidence'}, {'warning_problemas': ['local-warning']}):
            payload = self.payload([self.older(**changes)])
            with self.subTest(changes=changes):
                self.assertEqual(self.project(payload), self.access.filter_map_payload(payload, [], []))

    def test_disabled_failed_and_expired_readers_keep_original_response(self):
        for state in ('disabled', 'failed', 'expired'):
            if state != 'disabled':
                self.load()
            if state == 'failed':
                with patch.object(reader, 'fetch_snapshot', side_effect=RuntimeError('PRIVATE')):
                    self.assertFalse(reader.refresh(MagicMock()))
            with patch.object(reader, 'monotonic', return_value=111), patch.object(reader, 'fetch_snapshot') as fetch:
                payload = self.payload([self.older()])
                self.assertEqual(self.project(payload), self.access.filter_map_payload(payload, [], []))
            fetch.assert_not_called()

    def test_unmapped_devices_are_not_assigned_or_replaced_from_sql(self):
        self.load()
        payload = self.payload([])
        payload['unmapped']['switches'] = [self.older(regional='UNBOUND')]
        with patch.object(reader, '_batch_snapshot') as snapshot:
            self.assertEqual(self.project(payload), self.access.filter_map_payload(payload, [], []))
        snapshot.assert_not_called()

    def test_one_memory_batch_per_regional_and_duplicate_ip_does_not_merge_identity(self):
        self.load()
        records = [deepcopy(self.record) for _ in range(10)] + [dict(self.record, hostid='200')]
        with patch.object(reader, 'enabled', return_value=True) as enabled:
            result = self.project(self.payload(records))
        enabled.assert_called_once_with()
        self.assertEqual(len(result['regionais'][0]['switches']), 11)
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['mapa']['fontes'],
                         {'postgresql': 10, 'cache_local': 1})

    def route(self, cached, *, age=0, refresh=False, fail=False):
        collect, start = MagicMock(), MagicMock(return_value=True)
        if fail:
            start.side_effect = RuntimeError('synthetic')
        built = self.payload([self.older()])
        save = MagicMock(side_effect=deepcopy)
        function = load_function('api_mapa_dados', {
            'request': types.SimpleNamespace(args={'refresh': '1'} if refresh else {}),
            '_mapa_carregar_cache': lambda: (deepcopy(cached), age),
            '_mapa_cache_esta_fresco': lambda value: value <= 300,
            '_mapa_iniciar_refresh_background': start, '_mapa_sincronizar_manutencoes_payload': MagicMock(),
            '_mapa_atualizar_fontes_operacionais': collect,
            '_montar_dados_mapa_monitoramento': lambda: deepcopy(built), '_mapa_salvar_cache': save,
            '_mapa_filtrar_payload_leitura': self.project, 'jsonify': lambda value: value,
            'current_app': types.SimpleNamespace(logger=MagicMock()),
        })
        return function(), collect, start, save, built

    def test_every_cached_map_response_projects_without_changing_refresh_rules(self):
        self.load()
        for age, refresh, fail, status in ((0, False, False, 'fresh'), (600, False, False, 'refreshing'),
                                           (0, True, False, 'refreshing'), (600, False, True, 'stale_error')):
            with self.subTest(status=status):
                result, collect, start, save, _ = self.route(self.payload([self.older()]), age=age, refresh=refresh, fail=fail)
                self.assertEqual(result['cache_status'], status)
                self.assertEqual(result['regionais'][0]['switches'][0]['status'], self.record['status'])
                collect.assert_not_called()
                save.assert_not_called()
                self.assertEqual(start.call_count, int(refresh or age > 300))

    def test_initial_map_build_is_saved_before_read_projection(self):
        self.load()
        result, collect, start, save, built = self.route(None)
        collect.assert_called_once_with()
        start.assert_not_called()
        save.assert_called_once_with(built)
        self.assertEqual(save.call_args.args[0]['regionais'][0]['switches'][0]['status'], 'offline')
        self.assertEqual(result['regionais'][0]['switches'][0]['status'], self.record['status'])

    def neural_payload(self, surface):
        payload = self.payload([self.older(modelo='manual', credential_ref='PRIVATE', senha='PRIVATE')])
        start, save = MagicMock(), MagicMock()
        function = load_function('_fluxo_neural_payload_atual', {
            '_mapa_carregar_cache': lambda: (deepcopy(payload), 600),
            '_mapa_cache_esta_fresco': lambda value: value <= 300, '_mapa_iniciar_refresh_background': start,
            '_mapa_sincronizar_manutencoes_payload': MagicMock(), '_mapa_salvar_cache': save,
            'PROJECT_ROOT': reader.CONFIG_PATH.parent, '_MAPA_CACHE_FILE': reader.CONFIG_PATH.parent / 'missing.json',
            '_filtrar_antenas_unifi_ocultas': lambda value: value, 'load_data': lambda group: {},
            '_mapa_encontrar_regional_unifi': MagicMock(), 'overlay_wifi_networks': lambda *args: {},
            '_mapa_filtrar_payload_leitura': self.project, 'build_neural_flow_payload': build_neural_flow_payload,
        })
        result = function(audit_surface=surface)
        start.assert_called_once_with()
        save.assert_not_called()
        return result

    def test_neural_flow_and_real_xlsx_share_scoped_evidence_without_secrets(self):
        self.load()
        for surface in ('fluxo_neural', 'exportacao_fluxo_neural'):
            payload = self.neural_payload(surface)
            device = next(item for item in payload['dispositivos'] if item['tipo'] == 'switches')
            self.assertIn({'rotulo': 'Status', 'valor': self.record['status']}, device['detalhes'])
            rows = build_neural_export_rows(payload, device_type='switches')
            workbook = load_workbook(BytesIO(build_neural_xlsx(rows)))
            self.assertEqual(workbook.active.max_row, 2)
            self.assertNotIn('PRIVATE', repr(rows))
            self.assertNotIn('credential_ref', repr(rows))
            workbook.close()
        for surface in ('fluxo_neural', 'exportacao_fluxo_neural'):
            self.assertEqual(reader.read_audit_snapshot()['por_superficie'][surface]['fontes']['postgresql'], 1)

    def test_export_endpoint_keeps_filters_and_selects_export_surface(self):
        projected, build_rows = MagicMock(return_value={}), MagicMock(return_value=[])
        response = types.SimpleNamespace(headers={})
        function = load_function('api_fluxo_neural_exportar_xlsx', {
            'request': types.SimpleNamespace(args={'regional': 'REG_TLSV_POA', 'tipo': 'switches', 'busca': 'SW'}),
            '_fluxo_neural_payload_atual': projected, 'build_neural_export_rows': build_rows,
            'build_neural_xlsx': lambda rows: b'fixture', 'BytesIO': BytesIO, 'datetime': datetime,
            'send_file': lambda *args, **kwargs: response,
            'current_app': types.SimpleNamespace(logger=MagicMock()), 'jsonify': lambda value: value,
        })
        self.assertIs(function(), response)
        projected.assert_called_once_with(audit_surface='exportacao_fluxo_neural')
        build_rows.assert_called_once_with({}, regional_id='REG_TLSV_POA', device_type='switches', query='SW')
        self.assertEqual(response.headers['Cache-Control'], 'no-store, max-age=0')

    def test_audit_reports_separate_sources_for_all_three_consumers_without_sql(self):
        self.load()
        for surface in ('mapa', 'fluxo_neural', 'exportacao_fluxo_neural'):
            self.project(self.payload(), audit_surface=surface)
        reader._publish_status('leitura_preparada', 1)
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
        self.assertNotIn(self.record['ip'], output.getvalue())


if __name__ == '__main__':
    unittest.main()
