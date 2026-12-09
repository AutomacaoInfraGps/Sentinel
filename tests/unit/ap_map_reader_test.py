"""Scoped native AP reconciliation and SQL validation, without cache writes."""

from copy import deepcopy
from datetime import datetime, timedelta
from io import BytesIO
import importlib.util
import io
import json
import sys
import types
import unittest
from unittest.mock import MagicMock, patch

from openpyxl import load_workbook

from fluxo_neural import build_neural_flow_payload, build_neural_export_rows, build_neural_xlsx
from scripts.database import audit_ap_reader as audit
from services import ap_reader as reader
from services import ap_operational
from tests.unit import ap_reader_test as fixtures
from tests.unit import ap_notifications_reader_test as notice_fixtures
from tests.unit import firewall_map_reader_test as map_fixtures
from tests.unit.vpn_manager_only_test import load_function
from tests.unit.operational_ap_shadow_test import NOW, REGIONS


class ApMapReaderTest(unittest.TestCase):
    prepare = fixtures.ApReaderTest.prepare
    enable = fixtures.ApReaderTest.enable
    load = fixtures.ApReaderTest.load
    offline = notice_fixtures.ApNotificationsReaderTest.offline
    route = map_fixtures.FirewallMapReaderTest.route
    assert_unchanged = map_fixtures.FirewallMapReaderTest.assert_unchanged

    def setUp(self):
        fixtures.ApReaderTest.setUp(self)
        spec = importlib.util.spec_from_file_location('_ap_map_scope', reader.ROOT / 'regional_access.py')
        self.access = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {'config': types.SimpleNamespace(PROJECT_ROOT=self.config.parent)}):
            spec.loader.exec_module(self.access)
        self.scope = {'allowed': {'REG_BAHIA', 'REG_DENIED'}, 'corporate': True, 'full_view': True}
        scope = patch.object(self.access, 'access_scope', side_effect=lambda *args: self.scope)
        scope.start()
        self.addCleanup(scope.stop)
        self.cache = MagicMock(return_value={'controller': self.native['controller']})
        self.namespace = {
            '_MAPA_REGIONAL_ESTADOS': {}, '_current_user_groups': lambda: ['synthetic'],
            '_available_regional_codes': lambda: ['REG_BAHIA', 'REG_DENIED'],
            'filter_map_payload': self.access.filter_map_payload, 'load_data': self.cache,
            '_display_regional_catalog': lambda: REGIONS['regionais'],
            '_mapa_projetar_switches_leitura': lambda payload, **kwargs: False,
            '_mapa_projetar_links_leitura': lambda payload, **kwargs: False,
            '_mapa_projetar_firewalls_leitura': lambda payload, **kwargs: None,
            'fortimanager_vpn_reader': types.SimpleNamespace(project_records=lambda rows, **kwargs: deepcopy(rows)),
        }
        for name in ('_mapa_status', '_mapa_criar_regional', '_mapa_adicionar_alerta', '_mapa_recalcular_regionais',
                     '_mapa_projetar_antenas_leitura', '_mapa_filtrar_payload_leitura'):
            load_function(name, self.namespace)
        self.recalculate = self.namespace['_mapa_recalcular_regionais']
        self.project = self.namespace['_mapa_filtrar_payload_leitura']

    def map_payload(self, records=None):
        regional = self.namespace['_mapa_criar_regional']('REG_BAHIA')
        regional['aps'] = deepcopy([self.record] if records is None else records)
        regional['links'] = [{'nome': 'WAN', 'status': 'online'}]
        self.recalculate({'REG_BAHIA': regional})
        return {'regionais': [regional], 'unmapped': {'aps': [], 'vpns': []},
                'cache_status': 'fresh', 'cache_idade_segundos': 0,
                'cache_atualizado_em': 'original-cache-time', 'fontes': {'atualizado_em': 'original-source-time'}}

    def older(self):
        return dict(self.record, coletado_em='2026-11-17T11:00:00Z')

    def counts(self, surface='mapa'):
        return reader.read_audit_snapshot()['por_superficie'][surface]['fontes']

    def test_concordance_preserves_complete_payload_and_reads_endpoint_once_without_sql_or_recalculation(self):
        self.load()
        payload = self.map_payload([dict(self.record, em_manutencao=False, metadata={'keep': True})])
        with patch.object(reader, 'fetch_snapshot') as fetch, \
                patch.dict(self.namespace, {'_mapa_recalcular_regionais': MagicMock()}) as namespace:
            self.assert_unchanged(payload)
            namespace['_mapa_recalcular_regionais'].assert_not_called()
        fetch.assert_not_called()
        self.cache.assert_called_once_with('unifi')
        self.assertEqual(self.counts(), {'postgresql': 1, 'cache_local': 0})
        self.assertNotIn('regional', payload['regionais'][0]['aps'][0])

    def test_denied_empty_unmapped_and_parent_protection_never_load_endpoint_or_memory(self):
        self.load()
        self.scope = {'allowed': {'REG_DENIED'}, 'corporate': False, 'full_view': False}
        self.project(self.map_payload())
        self.scope = {'allowed': {'REG_BAHIA'}, 'corporate': True, 'full_view': True}
        with patch.object(reader, '_batch_snapshot') as memory:
            for changes in ({'em_manutencao': True}, {'ativo': False}, {'status': 'maintenance'}, {'status': 'inativo'}):
                payload = self.map_payload()
                payload['regionais'][0].update(changes)
                self.assert_unchanged(payload)
            payload = self.map_payload([])
            payload['unmapped']['aps'] = [deepcopy(self.record)]
            self.assert_unchanged(payload)
        memory.assert_not_called()
        self.cache.assert_not_called()

    def test_all_batches_share_one_endpoint_read_and_never_cross_regional_binding(self):
        self.load()
        payload = self.map_payload()
        other = deepcopy(payload['regionais'][0])
        other['codigo'] = 'REG_DENIED'
        payload['regionais'].append(other)
        self.assert_unchanged(payload)
        self.cache.assert_called_once_with('unifi')
        self.assertEqual(self.counts(), {'postgresql': 1, 'cache_local': 1})

    def test_mac_site_binding_and_controller_conflicts_never_guess_by_name_or_ip(self):
        self.load()
        rows = [dict(self.record, **changes) for changes in (
            {'mac': None}, {'mac': '00:11:22:33:44:66'}, {'site_id': 'OTHER'},
            {'regional': 'REG_DENIED'}, {'codigo_regional': 'REG_DENIED'}, {'controladora_id': 'OTHER'})]
        self.assert_unchanged(self.map_payload(rows))
        self.cache.return_value = {'controller': {'ip': '192.0.2.99', 'porta': 8443}}
        self.assert_unchanged(self.map_payload())
        self.assertEqual(self.counts(), {'postgresql': 0, 'cache_local': 7})

    def test_protected_unconfirmed_different_clock_and_content_conflicts_stay_local(self):
        self.load()
        rows = [dict(self.record, **changes) for changes in (
            {'em_manutencao': True}, {'ativo': False}, {'status': 'maintenance'},
            {'coleta_status_confirmada': False}, {'coletado_em': '2026-11-17T11:00:00Z'},
            {'coletado_em': '2026-11-17T12:00:01Z'}, {'firmware': 'OTHER'}, {'clientes': 999})]
        self.assert_unchanged(self.map_payload(rows))
        self.assertEqual(self.counts(), {'postgresql': 0, 'cache_local': len(rows)})

    def test_concordant_offline_alert_and_maintenance_totals_are_not_rewritten(self):
        self.offline()
        self.load()
        payload = self.map_payload()
        self.assertTrue(self.assert_unchanged(payload)['regionais'][0]['alertas'])
        self.assertEqual(self.counts()['postgresql'], 1)

    def test_disabled_expired_missing_endpoint_and_reader_failure_preserve_payload(self):
        for mode in ('disabled', 'expired', 'missing', 'failure'):
            self.load()
            if mode == 'disabled':
                self.config.write_text('{"enabled":false}')
            self.cache.return_value = {} if mode == 'missing' else {'controller': self.native['controller']}
            with patch.object(reader, 'monotonic', return_value=111 if mode == 'expired' else 100), \
                    patch.object(reader, 'fetch_snapshot') as fetch:
                if mode == 'failure':
                    with patch.object(reader, 'project_records', side_effect=RuntimeError('SECRET')):
                        self.assert_unchanged(self.map_payload())
                else:
                    self.assert_unchanged(self.map_payload())
            fetch.assert_not_called()
        self.cache.side_effect = OSError('SECRET')
        self.assert_unchanged(self.map_payload())

    def test_map_route_keeps_existing_refresh_policy_and_never_saves_projection(self):
        self.load()
        for age, refresh, fail, status in ((0, False, False, 'fresh'), (600, False, False, 'refreshing'),
                                          (0, True, False, 'refreshing'), (600, False, True, 'stale_error')):
            payload = self.map_payload()
            result, collect, start, save, _ = self.route(payload, age=age, refresh=refresh, fail=fail)
            self.assertEqual(result['cache_status'], status)
            self.assertEqual(result['regionais'][0]['aps'], payload['regionais'][0]['aps'])
            collect.assert_not_called()
            save.assert_not_called()
            self.assertEqual(start.call_count, int(refresh or age > 300))

    def test_initial_map_build_is_saved_before_validation(self):
        self.load()
        result, collect, start, save, built = self.route(None)
        collect.assert_called_once_with()
        start.assert_not_called()
        save.assert_called_once_with(built)
        self.assertEqual(result['regionais'][0]['aps'], built['regionais'][0]['aps'])
        self.assertEqual(self.counts()['postgresql'], 0)

    def test_neural_and_real_xlsx_preserve_devices_and_exclude_private_fields(self):
        self.load()
        for surface in ('fluxo_neural', 'exportacao_fluxo_neural'):
            payload = self.map_payload([dict(self.record, credential_ref='SECRET_CREDENTIAL', rf_private='SECRET_RF')])
            start, save = MagicMock(), MagicMock()
            function = load_function('_fluxo_neural_payload_atual', {
                '_mapa_carregar_cache': lambda: (deepcopy(payload), 0),
                '_mapa_cache_esta_fresco': lambda age: age <= 300, '_mapa_iniciar_refresh_background': start,
                '_mapa_sincronizar_manutencoes_payload': MagicMock(), '_mapa_salvar_cache': save,
                'PROJECT_ROOT': self.config.parent, '_MAPA_CACHE_FILE': self.config.parent / 'missing.json',
                '_filtrar_antenas_unifi_ocultas': lambda data: data, 'load_data': lambda group: {},
                '_mapa_encontrar_regional_unifi': MagicMock(), 'overlay_wifi_networks': lambda *args: {},
                '_mapa_filtrar_payload_leitura': self.project, 'build_neural_flow_payload': build_neural_flow_payload,
            })
            result = function(audit_surface=surface)
            start.assert_not_called()
            save.assert_not_called()
            expected = build_neural_flow_payload(self.access.filter_map_payload(payload, [], []))
            self.assertEqual(result['dispositivos'], expected['dispositivos'])
            rows = build_neural_export_rows(result, device_type='aps')
            workbook = load_workbook(BytesIO(build_neural_xlsx(rows)))
            self.assertEqual(workbook.active.max_row, 2)
            self.assertNotIn('SECRET', repr(rows))
            self.assertEqual(rows[0]['MAC'], self.record['mac'])
            workbook.close()
            self.assertEqual(self.counts(surface)['postgresql'], 1)

    def test_export_route_preserves_ap_type_regional_and_search_filters(self):
        projected, build_rows = MagicMock(return_value={}), MagicMock(return_value=[])
        response = types.SimpleNamespace(headers={})
        function = load_function('api_fluxo_neural_exportar_xlsx', {
            'request': types.SimpleNamespace(args={'regional': 'REG_BAHIA', 'tipo': 'aps', 'busca': 'AP'}),
            '_fluxo_neural_payload_atual': projected, 'build_neural_export_rows': build_rows,
            'build_neural_xlsx': lambda rows: b'fixture', 'BytesIO': BytesIO, 'datetime': datetime,
            'send_file': lambda *args, **kwargs: response,
            'current_app': types.SimpleNamespace(logger=MagicMock()), 'jsonify': lambda value: value,
        })
        self.assertIs(function(), response)
        projected.assert_called_once_with(audit_surface='exportacao_fluxo_neural')
        build_rows.assert_called_once_with({}, regional_id='REG_BAHIA', device_type='aps', query='AP')
        self.assertEqual(response.headers['Cache-Control'], 'no-store, max-age=0')

    def test_audit_has_separate_sanitized_counters_for_all_three_surfaces(self):
        self.load()
        for surface in ('mapa', 'fluxo_neural', 'exportacao_fluxo_neural'):
            self.assert_unchanged(self.map_payload(), surface=surface)
        reader._publish_status('leitura_preparada', 1)
        with patch.object(audit, 'datetime', wraps=datetime) as clock, patch.object(reader, 'fetch_snapshot') as fetch, \
                patch('sys.stdout', new_callable=io.StringIO) as output:
            clock.now.return_value = self.now
            self.assertEqual(audit.main([]), 0)
        fetch.assert_not_called()
        report = json.loads(output.getvalue())
        for surface in ('mapa', 'fluxo_neural', 'exportacao_fluxo_neural'):
            self.assertEqual(report['leituras_observadas']['por_superficie'][surface]['fontes']['postgresql'], 1)
        self.assertEqual(report['leituras_observadas']['fontes']['postgresql'], 0)
        for value in (self.record['ip'], self.record['mac'], 'PRIVATE', 'SECRET'):
            self.assertNotIn(value, output.getvalue())

    def test_all_three_surfaces_reconcile_newer_native_cache_without_mutating_sources_or_cache_age(self):
        self.load()
        self.cache.return_value = deepcopy(self.native)
        for surface in ('mapa', 'fluxo_neural', 'exportacao_fluxo_neural'):
            payload = self.map_payload([dict(self.older(), status='offline', clientes=999,
                                            descricao=self.record['modelo'], metadata={'keep': True})])
            before = deepcopy(payload)
            with patch.object(ap_operational, 'datetime', wraps=datetime) as clock, \
                    patch.object(reader, 'fetch_snapshot') as fetch:
                clock.now.return_value = NOW + timedelta(seconds=1)
                result = self.project(payload, audit_surface=surface)
            fetch.assert_not_called()
            self.assertEqual(payload, before)
            self.assertEqual(self.cache.return_value, self.native)
            item = result['regionais'][0]['aps'][0]
            self.assertEqual(item['status'], 'online')
            self.assertEqual(item['coletado_em'], self.record['coletado_em'])
            self.assertEqual(item['metadata'], {'keep': True})
            self.assertNotIn('regional', item)
            self.assertEqual(result['regionais'][0]['totais']['aps_online'], 1)
            self.assertEqual(result['regionais'][0]['totais']['aps_offline'], 0)
            self.assertEqual(result['regionais'][0]['alertas'], [])
            self.assertEqual(result['resumo']['aps_online'], 1)
            for key in ('cache_status', 'cache_idade_segundos', 'cache_atualizado_em', 'fontes'):
                self.assertEqual(result[key], before[key])
            self.assertEqual(self.counts(surface), {'postgresql': 1, 'cache_local': 0})

    def test_new_offline_measurement_updates_alerts_and_real_xlsx_consistently(self):
        self.offline()
        self.load()
        self.cache.return_value = deepcopy(self.native)
        payload = self.map_payload([dict(self.older(), status='online')])
        with patch.object(ap_operational, 'datetime', wraps=datetime) as clock:
            clock.now.return_value = NOW + timedelta(seconds=1)
            projected = self.project(payload, audit_surface='exportacao_fluxo_neural')
        self.assertEqual(projected['regionais'][0]['totais']['aps_offline'], 1)
        self.assertTrue(projected['regionais'][0]['alertas'])
        rows = build_neural_export_rows(build_neural_flow_payload(projected), device_type='aps')
        self.assertEqual(rows[0]['Status'], 'offline')
        workbook = load_workbook(BytesIO(build_neural_xlsx(rows)))
        header = [cell.value for cell in workbook.active[1]]
        self.assertEqual(workbook.active.cell(2, header.index('Status') + 1).value, 'offline')
        workbook.close()
        self.assertEqual(payload['regionais'][0]['aps'][0]['status'], 'online')

    def test_reconciliation_does_not_remove_absent_records_or_override_protected_or_cross_site_aps(self):
        self.load()
        self.cache.return_value = deepcopy(self.native)
        for changes in ({'mac': '00:11:22:33:44:66'}, {'site_id': 'OTHER'}, {'regional': 'REG_DENIED'},
                        {'em_manutencao': True}, {'ativo': False}, {'status': 'maintenance'},
                        {'coleta_status_confirmada': False}, {'coletado_em': self.record['coletado_em']}):
            row = dict(self.older(), clientes=999, **changes)
            with patch.object(ap_operational, 'datetime', wraps=datetime) as clock:
                clock.now.return_value = NOW + timedelta(seconds=1)
                self.assert_unchanged(self.map_payload([row]))
        self.assertEqual(self.counts()['postgresql'], 0)

    def test_reconciliation_only_recalculates_changed_regional_and_keeps_other_groups_and_unmapped(self):
        self.load()
        self.cache.return_value = deepcopy(self.native)
        payload = self.map_payload([self.older()])
        protected = deepcopy(payload['regionais'][0])
        protected.update(codigo='REG_DENIED', status='inativo', ativo=False)
        payload['regionais'].append(protected)
        payload['unmapped']['aps'] = [dict(self.older(), nome='UNMAPPED')]
        before = deepcopy(payload)
        recalculate = MagicMock(wraps=self.recalculate)
        with patch.object(ap_operational, 'datetime', wraps=datetime) as clock, \
                patch.dict(self.namespace, {'_mapa_recalcular_regionais': recalculate}):
            clock.now.return_value = NOW + timedelta(seconds=1)
            result = self.project(payload)
        self.assertEqual(set(recalculate.call_args.args[0]), {'REG_BAHIA'})
        self.assertEqual(result['regionais'][1], before['regionais'][1])
        self.assertEqual(result['unmapped'], before['unmapped'])
        for group in ('links', 'switches', 'servidores', 'firewalls', 'vpns', 'admins'):
            self.assertEqual(result['regionais'][0][group], before['regionais'][0][group])

    def test_disabled_invalid_or_old_native_cache_and_reader_failure_do_not_change_map(self):
        for mode in ('disabled', 'invalid', 'old', 'reader_failure'):
            self.load()
            self.cache.return_value = deepcopy(self.native)
            if mode == 'disabled':
                self.config.write_text('{"enabled":false}')
            if mode == 'invalid':
                self.cache.return_value['aps'][0]['site_id'] = 'OTHER'
            with patch.object(ap_operational, 'datetime', wraps=datetime) as clock:
                clock.now.return_value = NOW + timedelta(hours=7) if mode == 'old' else NOW + timedelta(seconds=1)
                if mode == 'reader_failure':
                    with patch.object(reader, 'project_records', side_effect=RuntimeError('SECRET')):
                        self.assert_unchanged(self.map_payload([self.older()]))
                else:
                    self.assert_unchanged(self.map_payload([self.older()]))

    def test_rbac_denial_precedes_preparing_full_native_cache(self):
        self.load()
        self.cache.return_value = deepcopy(self.native)
        self.scope = {'allowed': {'REG_DENIED'}, 'corporate': False, 'full_view': False}
        with patch.object(ap_operational, 'prepare_observations') as prepare:
            self.assertEqual(self.project(self.map_payload())['regionais'], [])
        prepare.assert_not_called()
        self.cache.assert_not_called()


if __name__ == '__main__':
    unittest.main()
