"""Scoped map, neural and XLSX responses use link evidence without cache mutation."""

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
from services import link_reader as reader
from scripts.database import audit_link_reader as audit
from tests.unit import link_reader_test as fixtures
from tests.unit import switch_map_reader_test as map_fixtures
from tests.unit.vpn_manager_only_test import load_function


ROOT = Path(__file__).resolve().parents[2]


class LinkMapReaderTest(unittest.TestCase):
    enable = fixtures.LinkReaderTest.enable
    load = fixtures.LinkReaderTest.load
    route = map_fixtures.SwitchMapReaderTest.route

    def setUp(self):
        fixtures.LinkReaderTest.setUp(self)
        spec = importlib.util.spec_from_file_location('_link_map_scope', ROOT / 'regional_access.py')
        self.access = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {'config': types.SimpleNamespace(PROJECT_ROOT=self.config.parent)}):
            spec.loader.exec_module(self.access)
        self.scope = {'allowed': {'REG_A', 'REG_B'}, 'corporate': True, 'full_view': True}
        scope = patch.object(self.access, 'access_scope', side_effect=lambda *args: self.scope)
        scope.start()
        self.addCleanup(scope.stop)
        self.namespace = {
            '_MAPA_REGIONAL_ESTADOS': {}, '_current_user_groups': lambda: ['synthetic'],
            '_available_regional_codes': lambda: ['REG_A', 'REG_B'],
            'filter_map_payload': self.access.filter_map_payload,
            '_mapa_projetar_switches_leitura': lambda payload, **kwargs: False,
            '_mapa_projetar_firewalls_leitura': lambda payload, **kwargs: None,
            '_mapa_projetar_antenas_leitura': lambda payload, **kwargs: None,
            'fortimanager_vpn_reader': types.SimpleNamespace(
                project_records=lambda records, **kwargs: [dict(record) for record in records]),
        }
        for name in ('_mapa_criar_regional', '_mapa_adicionar_alerta', '_mapa_recalcular_regionais',
                     '_mapa_projetar_links_leitura', '_mapa_filtrar_payload_leitura'):
            load_function(name, self.namespace)
        self.recalculate = self.namespace['_mapa_recalcular_regionais']
        self.project = self.namespace['_mapa_filtrar_payload_leitura']

    def payload(self, records=None):
        regional = self.namespace['_mapa_criar_regional']('REG_A')
        regional['links'] = deepcopy([self.record] if records is None else records)
        regional['switches'] = [{'nome': 'Switch', 'status': 'online'}]
        regional['ultima_atualizacao_mapa'] = 'original-regional-time'
        self.recalculate({'REG_A': regional})
        return {
            'regionais': [regional], 'unmapped': {'links': [], 'vpns': [], 'switches': []},
            'cache_status': 'stale_refreshing', 'cache_idade_segundos': 600,
            'cache_atualizado_em': 'original-cache-time', 'fontes': {'atualizado_em': 'original-source-time'},
        }

    def older(self, **changes):
        return dict(self.record, **{'status': 'offline', 'packet_loss_percent': 100,
                                   'coletado_em': '2026-12-08T12:00:00Z',
                                   'ultima_verificacao': '2026-12-08T09:00:00', **changes})

    def test_equal_observation_counts_sql_without_recalculation_or_response_changes(self):
        self.load()
        payload = self.payload()
        with patch.dict(self.namespace, {'_mapa_recalcular_regionais': MagicMock()}) as namespace, \
                patch.object(reader, 'fetch_snapshot') as fetch:
            self.assertEqual(self.project(payload), self.access.filter_map_payload(payload, [], []))
            namespace['_mapa_recalcular_regionais'].assert_not_called()
        fetch.assert_not_called()
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['mapa']['fontes']['postgresql'], 1)

    def test_newer_sql_changes_response_only_and_recalculates_existing_alert_rules(self):
        self.load()
        record = self.older(provedor='manual', velocidade='1 Gbps', papel_link='backup', interface_local='lan')
        payload = self.payload([record])
        before = deepcopy(payload)
        self.assertEqual(payload['regionais'][0]['totais']['links_offline'], 1)
        result = self.project(payload)
        self.assertEqual(payload, before)
        link = result['regionais'][0]['links'][0]
        self.assertEqual(link['status'], 'online')
        self.assertEqual(link['ultima_verificacao'], '2026-12-08T10:00:00')
        self.assertEqual(result['resumo']['links_offline'], 0)
        self.assertEqual(result['regionais'][0]['totais']['links_online'], 1)
        for field in ('provedor', 'velocidade', 'papel_link', 'interface_local'):
            self.assertEqual(link[field], record[field])
        for field in ('cache_status', 'cache_idade_segundos', 'cache_atualizado_em', 'fontes'):
            self.assertEqual(result[field], before[field])
        self.assertEqual(result['regionais'][0]['switches'], before['regionais'][0]['switches'])
        self.assertEqual(result['regionais'][0]['ultima_atualizacao_mapa'], 'original-regional-time')

    def test_parent_binding_is_not_added_to_devices_and_conflicting_hints_are_rejected(self):
        self.load()
        for record in (self.older(), self.older(regional='REG_A')):
            result = self.project(self.payload([record]))['regionais'][0]['links'][0]
            self.assertEqual(result['status'], 'online')
            self.assertEqual('regional' in result, 'regional' in record)
        for changes in ({'regional': 'REG_B'}, {'codigo_regional': 'REG_B'}, {'id': 'OTHER'},
                        {'ip': '198.51.100.99'}, {'interface_monitorada': 'OTHER'}):
            payload = self.payload([self.older(**changes)])
            self.assertEqual(self.project(payload), self.access.filter_map_payload(payload, [], []))

    def test_scope_and_parent_maintenance_precede_reader_access(self):
        self.load()
        self.scope = {'allowed': {'REG_B'}, 'corporate': False, 'full_view': False}
        with patch.object(reader, '_batch_snapshot') as snapshot:
            self.assertEqual(self.project(self.payload())['regionais'], [])
        snapshot.assert_not_called()
        self.scope = {'allowed': {'REG_A'}, 'corporate': True, 'full_view': True}
        for changes in ({'em_manutencao': True}, {'ativo': False}, {'status': 'maintenance'}, {'status': 'inativo'}):
            payload = self.payload([self.older()])
            payload['regionais'][0].update(changes)
            with patch.object(reader, '_batch_snapshot') as snapshot:
                self.assertEqual(self.project(payload), self.access.filter_map_payload(payload, [], []))
            snapshot.assert_not_called()

    def test_unmapped_links_are_not_assigned_from_sql(self):
        self.load()
        payload = self.payload([])
        payload['unmapped']['links'] = [self.older()]
        with patch.object(reader, '_batch_snapshot') as snapshot:
            self.assertEqual(self.project(payload), self.access.filter_map_payload(payload, [], []))
        snapshot.assert_not_called()

    def test_protected_unconfirmed_newer_local_and_raw_evidence_remain_local(self):
        self.load()
        for changes in ({'coleta_status_confirmada': False}, {'coletado_em': None},
                        {'coletado_em': '2026-12-08T13:30:00Z'}, {'ativo': False},
                        {'em_manutencao': True}, {'sla_data': {'raw': True}},
                        {'status_reason': 'original'}, {'status': 'maintenance'}):
            payload = self.payload([self.older(**changes)])
            self.assertEqual(self.project(payload), self.access.filter_map_payload(payload, [], []))

    def test_one_batch_per_regional_and_duplicate_ips_do_not_merge_identities(self):
        self.load()
        records = [deepcopy(self.record) for _ in range(10)] + [dict(self.record, id='OTHER')]
        with patch.object(reader, 'enabled', return_value=True) as enabled:
            result = self.project(self.payload(records))
        enabled.assert_called_once_with()
        self.assertEqual(len(result['regionais'][0]['links']), 11)
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['mapa']['fontes'],
                         {'postgresql': 10, 'cache_local': 1})

    def test_disabled_expired_and_failed_reader_preserve_response(self):
        for mode in ('disabled', 'expired', 'failed'):
            if mode != 'disabled':
                self.load()
            payload = self.payload([self.older()])
            with patch.object(reader, 'monotonic', return_value=111), patch.object(reader, 'fetch_snapshot') as fetch:
                if mode == 'failed':
                    with patch.object(reader, 'project_records', side_effect=RuntimeError('SECRET')):
                        result = self.project(payload)
                else:
                    result = self.project(payload)
            fetch.assert_not_called()
            self.assertEqual(result, self.access.filter_map_payload(payload, [], []))

    def test_all_cached_map_responses_project_without_changing_refresh_scheduling(self):
        self.load()
        for age, refresh, fail, status in ((0, False, False, 'fresh'), (600, False, False, 'refreshing'),
                                          (0, True, False, 'refreshing'), (600, False, True, 'stale_error')):
            result, collect, start, save, _ = self.route(self.payload([self.older()]), age=age, refresh=refresh, fail=fail)
            self.assertEqual(result['cache_status'], status)
            self.assertEqual(result['regionais'][0]['links'][0]['status'], 'online')
            collect.assert_not_called()
            save.assert_not_called()
            self.assertEqual(start.call_count, int(refresh or age > 300))

    def test_initial_map_build_is_saved_before_projection(self):
        self.load()
        result, collect, start, save, built = self.route(None)
        collect.assert_called_once_with()
        start.assert_not_called()
        save.assert_called_once_with(built)
        self.assertEqual(save.call_args.args[0]['regionais'][0]['links'][0]['status'], 'offline')
        self.assertEqual(result['regionais'][0]['links'][0]['status'], 'online')

    def test_neural_and_real_xlsx_use_same_evidence_without_secret_fields(self):
        self.load()
        for surface in ('fluxo_neural', 'exportacao_fluxo_neural'):
            payload = self.payload([self.older(provedor='manual', credential_ref='SECRET_CREDENTIAL')])
            start, save = MagicMock(), MagicMock()
            function = load_function('_fluxo_neural_payload_atual', {
                '_mapa_carregar_cache': lambda: (deepcopy(payload), 600),
                '_mapa_cache_esta_fresco': lambda age: age <= 300, '_mapa_iniciar_refresh_background': start,
                '_mapa_sincronizar_manutencoes_payload': MagicMock(), '_mapa_salvar_cache': save,
                'PROJECT_ROOT': self.config.parent, '_MAPA_CACHE_FILE': self.config.parent / 'missing.json',
                '_filtrar_antenas_unifi_ocultas': lambda data: data, 'load_data': lambda group: {},
                '_mapa_encontrar_regional_unifi': MagicMock(), 'overlay_wifi_networks': lambda *args: {},
                '_mapa_filtrar_payload_leitura': self.project, 'build_neural_flow_payload': build_neural_flow_payload,
            })
            result = function(audit_surface=surface)
            start.assert_called_once_with()
            save.assert_not_called()
            device = next(item for item in result['dispositivos'] if item['tipo'] == 'links')
            self.assertIn({'rotulo': 'Status', 'valor': 'online'}, device['detalhes'])
            rows = build_neural_export_rows(result, device_type='links')
            workbook = load_workbook(BytesIO(build_neural_xlsx(rows)))
            self.assertEqual(workbook.active.max_row, 2)
            self.assertNotIn('SECRET_CREDENTIAL', repr(rows))
            self.assertNotIn('SECRET_PRIVATE', repr(rows))
            self.assertNotIn('credential_ref', repr(rows))
            workbook.close()
            self.assertEqual(reader.read_audit_snapshot()['por_superficie'][surface]['fontes']['postgresql'], 1)

    def test_export_route_selects_export_surface_and_preserves_filters(self):
        projected, build_rows = MagicMock(return_value={}), MagicMock(return_value=[])
        response = types.SimpleNamespace(headers={})
        function = load_function('api_fluxo_neural_exportar_xlsx', {
            'request': types.SimpleNamespace(args={'regional': 'REG_A', 'tipo': 'links', 'busca': 'WAN'}),
            '_fluxo_neural_payload_atual': projected, 'build_neural_export_rows': build_rows,
            'build_neural_xlsx': lambda rows: b'fixture', 'BytesIO': BytesIO, 'datetime': datetime,
            'send_file': lambda *args, **kwargs: response,
            'current_app': types.SimpleNamespace(logger=MagicMock()), 'jsonify': lambda value: value,
        })
        self.assertIs(function(), response)
        projected.assert_called_once_with(audit_surface='exportacao_fluxo_neural')
        build_rows.assert_called_once_with({}, regional_id='REG_A', device_type='links', query='WAN')
        self.assertEqual(response.headers['Cache-Control'], 'no-store, max-age=0')

    def test_audit_reports_all_three_sources_separately_without_sql(self):
        self.load()
        for surface in ('mapa', 'fluxo_neural', 'exportacao_fluxo_neural'):
            self.project(self.payload(), audit_surface=surface)
        reader._publish_status('leitura_preparada', 1)
        with patch.object(audit, 'datetime', wraps=datetime) as clock, patch.object(reader, 'fetch_snapshot') as fetch, \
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
