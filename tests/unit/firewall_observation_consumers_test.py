import ast
from copy import deepcopy
from datetime import datetime, timedelta
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
from types import SimpleNamespace

from flask import Flask, current_app, request, jsonify

from services import firewall_observation_storage as storage, firewall_reader
from services.firewall_observation_repository import FirewallObservationError, FirewallObservationRepository
from services.regional_structure_repository import RegionalStructureError
from services.firewall_licenses import license_alert_flags
from tests.unit.firewall_observation_repository_test import Model, sample

ROOT = Path(__file__).resolve().parents[2]


class FirewallObservationConsumersTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(dir=ROOT, prefix='.test-fw-observation-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        (self.root / 'output').mkdir()
        self.source = self.root / 'output/dashboard_firewalls_cache.json'
        self.config, self.required = self.root / 'storage.json', self.root / 'required.json'
        for name, value in (('SOURCE_PATH', self.source), ('CONFIG_PATH', self.config), ('REQUIRED_PATH', self.required)):
            self.enterContext(patch.object(storage, name, value))
        self.enterContext(patch.dict('os.environ', {'COMPUTERNAME': 'RIGEL', 'SENTINEL_RUNTIME_MODE': 'production'}))
        self.config.write_text('{"backend":"postgresql"}')
        self.required.write_text('{"version":1}')
        self.db = Model()
        self.enterContext(patch('services.firewall_observation_repository._project_normalized', side_effect=self.db.project))
        self.repo = FirewallObservationRepository(connection_factory=self.db.connection)
        payload = sample()
        payload['firewalls_por_regional']['REG_TEST'][0]['licencas'][0].update(
            status='valid', expiracao=2000000000, dados_anteriores=False, status_indisponivel=False)
        self.original = deepcopy(payload)
        self.repo.initialize(payload)
        self.enterContext(patch.object(storage, 'FirewallObservationRepository', return_value=self.repo))
        self.enqueue = self.enterContext(patch('services.operational_postgres.enqueue_firewall_snapshot'))
        self.client = Mock()
        self.client.list_devices.return_value = {'result': [{'data': [{
            'name': 'PRIVATE_DEVICE', 'sn': 'PRIVATE_SERIAL', 'ip': '192.0.2.1',
            'status': 'ready', 'conn_status': 3, 'platform_str': 'FG-TEST'}]}]}
        self.client.proxy_monitor_license.return_value = {'forticare': {
            'expires': 2000000000, 'status': 'valid', 'type': 'support'}}
        self.app = Flask('firewall-observation-tests')
        self.fresh = Mock(side_effect=AssertionError('No derived cache in primary page'))
        self.ns = {'PROJECT_ROOT': self.root, 'datetime': datetime, 'json': json, 'deepcopy': deepcopy,
                   'request': request, 'current_app': current_app, 'jsonify': jsonify,
                   'RegionalStructureError': RegionalStructureError,
                   'FortiManagerClientError': RuntimeError, 'FortiManagerClient': Mock(return_value=self.client),
                   '_get_fortimanager_adom': lambda: 'synthetic',
                   '_display_regional_catalog': lambda: {'REG_TEST': {'nome': 'PRIVATE_REGIONAL'}},
                   '_resolver_regional_firewall': lambda name, groups: 'REG_TEST',
                   '_formatar_firmware_firewall': lambda device: '7.0.0',
                   '_device_fortimanager_desconectado': lambda device: False,
                   'catalog_from_fortimanager': lambda payload: {},
                   'assess_firewall_release': lambda *args: {'state': 'unknown', 'stale': False},
                   '_FIREWALL_ALERTA_DIAS': 60, '_LICENCA_STATUS_INDISPONIVEL': {'indisponivel', 'offline', 'unknown'},
                   'license_alert_flags': license_alert_flags, 'format_firmware': lambda value: value,
                   '_aplicar_fallback_forticare_device_data': lambda *args: None,
                   '_filter_regional_dict_for_current_user': lambda groups: {k: deepcopy(v) for k, v in groups.items() if k == 'REG_TEST'},
                   '_fresh_operational_records': self.fresh,
                   '_maintenance_for_display': lambda kind: [],
                   'gerenciador_switches': Mock(), 'apply_device_maintenance': lambda items, hosts, **kwargs: items,
                   'flash': Mock(), 'render_template': lambda *args, **kwargs: kwargs}
        self.ns['gerenciador_switches'].obter_hosts_em_manutencao_direta.return_value = []
        names = {'listar_firewalls', '_carregar_cache_dashboard', '_salvar_cache_dashboard',
                 '_list_cached_fortimanager_devices', '_get_cached_fortimanager_device', '_mapa_ler_json_output',
                 '_recalcular_totais_firewalls', '_status_firewall_disponibilidade', '_projetar_firewalls_pagina',
                 '_aplicar_ultima_licenca_valida', 'firewall_observation_unavailable'}
        nodes = [node for node in ast.parse((ROOT / 'web_config.py').read_text(encoding='utf-8-sig')).body
                 if isinstance(node, ast.FunctionDef) and node.name in names]
        self.assertEqual({node.name for node in nodes}, names)
        for node in nodes:
            node.decorator_list = []
        exec(compile(ast.Module(body=nodes, type_ignores=[]), 'web_config.py', 'exec'), self.ns)

    def collect(self):
        with self.app.test_request_context('/firewalls?refresh=1'), patch('sys.stdout', new_callable=io.StringIO):
            return self.ns['listar_firewalls'](return_data=True, force_refresh=True)

    def test_actual_collection_publishes_sql_once_without_touching_json_or_old_shadow(self):
        self.source.write_text('invalid old JSON')
        result = self.collect()
        self.assertEqual(self.repo.read().revision, 2)
        self.assertEqual(self.repo.read().payload, result)
        self.assertEqual(result['total_firewalls'], 1)
        self.assertEqual(self.source.read_text(), 'invalid old JSON')
        self.enqueue.assert_not_called()

    def test_real_normalization_and_release_assessment_are_persisted(self):
        from tests.unit.firewall_firmware_normalization_test import normalize
        from services.firewall_releases import assess, catalog_from_fortimanager
        self.ns.update(_formatar_firmware_firewall=normalize,
                       assess_firewall_release=assess,
                       catalog_from_fortimanager=catalog_from_fortimanager)
        device = self.client.list_devices.return_value['result'][0]['data'][0]
        device.update(os_ver='7.0', version=700, mr=4, patch=13, build=2933)
        self.client.list_firmware_versions.return_value = {'result': [{'data': {
            'status': 'success', 'version_list': [{'platform': 'FG-TEST', 'versions': [
                {'type': 'GA', 'version': '7.4.15'}, {'type': 'GA', 'version': '7.6.13'}]}]}}]}
        for primary in (True, False):
            with self.subTest(primary=primary):
                if not primary:
                    self.config.unlink()
                    self.required.unlink()
                result = self.collect()
                firewall = result['firewalls_por_regional']['REG_TEST'][0]
                self.assertEqual(firewall['firmware'], '7.4.13, build2933')
                self.assertEqual(firewall['firmware_update']['available_version'], '7.4.15')
                persisted = self.repo.read().payload if primary else json.loads(self.source.read_text(encoding='utf-8'))
                self.assertEqual(persisted, result)

    def test_failed_license_query_keeps_previous_expiry_with_explicit_stale_evidence(self):
        self.client.proxy_monitor_license.return_value = {'_erro': 'erro_consulta'}
        result = self.collect()
        license = result['firewalls_por_regional']['REG_TEST'][0]['licencas'][0]
        self.assertEqual(license['expiracao'], 2000000000)
        self.assertTrue(license['dados_anteriores'])
        self.assertTrue(license['status_indisponivel'])
        self.assertFalse(license['notificacao_expirada'])

    def test_inventory_failure_preserves_primary_report_without_writing_empty_state(self):
        self.client.login.side_effect = RuntimeError('synthetic unavailable')
        result = self.collect()
        self.assertFalse(result['success'])
        self.assertTrue(result['usando_cache'])
        self.assertEqual(self.repo.read().revision, 1)
        self.assertEqual(self.repo.read().payload, self.original)

    def test_refresh_with_empty_inventory_keeps_last_report_visible_and_unchanged(self):
        self.client.list_devices.return_value = {'result': [{'data': []}]}
        with self.app.test_request_context('/firewalls?refresh=1'), patch('sys.stdout', new_callable=io.StringIO):
            page = self.ns['listar_firewalls']()
        self.assertEqual(page['total_firewalls'], 1)
        self.assertTrue(page['usando_cache'])
        self.assertEqual(self.repo.read().payload, self.original)
        self.assertEqual(self.repo.read().revision, 1)

    def test_concurrent_collection_cannot_overwrite_newer_report(self):
        def newer(*args):
            current = self.repo.read()
            current.payload['total_firewalls'] = 99
            self.repo.save(current.payload, expected_revision=current.revision)
            return {'forticare': {'expires': 2000000000, 'status': 'valid'}}
        self.client.proxy_monitor_license.side_effect = newer
        with self.assertRaises(FirewallObservationError) as error:
            self.collect()
        self.assertEqual(error.exception.code, 'conflito')
        self.assertEqual(self.repo.read().payload['total_firewalls'], 99)
        self.assertFalse(self.source.exists())

    def test_primary_read_failure_stops_before_equipment_and_never_returns_zero_cache(self):
        self.db.row = None
        with self.assertRaises(FirewallObservationError):
            self.collect()
        self.ns['FortiManagerClient'].assert_not_called()

    def test_page_identity_and_map_helpers_read_sql_without_legacy_projection(self):
        self.source.write_text('invalid')
        with self.app.test_request_context('/firewalls'):
            page = self.ns['listar_firewalls']()
            self.assertEqual(page['total_firewalls'], 1)
        self.ns['FortiManagerClient'].assert_not_called()
        self.fresh.assert_not_called()
        self.assertEqual(self.ns['_list_cached_fortimanager_devices']()[0]['inventory_source'], 'postgresql_exclusivo')
        self.assertEqual(self.ns['_get_cached_fortimanager_device']('REG_TEST')['name'], 'PRIVATE_DEVICE')
        self.assertEqual(self.ns['_mapa_ler_json_output']('dashboard_firewalls_cache.json'), self.original)
        self.assertFalse(firewall_reader.enabled())
        with self.assertRaises(firewall_reader.FirewallReadError):
            firewall_reader.fetch_snapshot()

    def test_primary_cache_respects_ttl_but_remains_visible_without_ttl(self):
        now=datetime.now().replace(microsecond=0)
        clock=Mock(wraps=datetime); clock.now.return_value=now
        self.ns['datetime']=clock
        self.source.write_text('invalid JSON must never be consulted')
        for age,expected in ((3599,True),(3600,True),(3601,False),(-60,False)):
            current=self.repo.read()
            current.payload['atualizado_em']=(now-timedelta(seconds=age)).isoformat()
            self.repo.save(current.payload,expected_revision=current.revision)
            with self.app.test_request_context('/api/mapa/dados'):
                cached=self.ns['_carregar_cache_dashboard']('firewalls',ttl_seconds=3600)
                self.assertEqual(cached is not None,expected)
                self.assertIsNotNone(self.ns['_carregar_cache_dashboard']('firewalls'))
        self.ns['FortiManagerClient'].assert_not_called()
        self.assertEqual(self.source.read_text(),'invalid JSON must never be consulted')

    def test_map_cycle_recollects_expired_sql_report_and_reuses_fresh_report(self):
        from tests.unit.vpn_manager_only_test import load_function
        now=datetime.now().replace(microsecond=0)
        clock=Mock(wraps=datetime); clock.now.return_value=now
        self.ns['datetime']=clock
        current=self.repo.read(); current.payload['atualizado_em']=(now-timedelta(seconds=241)).isoformat()
        self.repo.save(current.payload,expected_revision=current.revision)
        order = []
        def links(**kwargs):
            order.append('links')
            return {'success': True}
        def unifi(*args, **kwargs):
            order.append('aps')
            return SimpleNamespace(returncode=0)
        self.ns['gerenciador_switches']._carregar_switches_api.side_effect = lambda: order.append('switches') or True
        self.client.login.side_effect = lambda: order.append('firewalls')
        namespace={**self.ns,'app':self.app,'sys':SimpleNamespace(executable='synthetic-python'),
            'subprocess':SimpleNamespace(run=Mock(side_effect=unifi)),
            '_executar_sincronizacao_links_todas_regionais':links}
        cycle=load_function('_mapa_atualizar_fontes_operacionais',namespace)
        with self.app.app_context(),patch('sys.stdout',new_callable=io.StringIO):
            result=cycle()
        self.assertTrue(result['firewalls']['success'])
        self.client.login.assert_called_once()
        self.assertEqual(order, ['links', 'switches', 'aps', 'firewalls'])
        self.assertEqual(self.repo.read().payload['atualizado_em'],now.isoformat())
        self.client.reset_mock()
        with self.app.app_context():
            result=cycle()
        self.assertTrue(result['firewalls']['success'])
        self.client.login.assert_not_called()

    def test_firewall_deadline_starts_background_cycle_even_with_fresh_map_cache(self):
        from services import firewall_refresh
        from tests.unit.vpn_manager_only_test import load_function
        now = datetime.now().replace(microsecond=0)
        clock = Mock(wraps=datetime)
        clock.now.return_value = now
        self.source.write_text('invalid JSON must not be consulted')
        cached = {'regionais': [], 'cache_atualizado_em': 'unchanged-map-time'}
        start = Mock(return_value=True)
        collect = Mock(side_effect=AssertionError('No equipment collection in the HTTP request'))
        namespace = {
            **self.ns, '_mapa_carregar_cache': lambda: (deepcopy(cached), 10),
            '_mapa_cache_esta_fresco': lambda age: True,
            '_mapa_sincronizar_manutencoes_payload': Mock(),
            '_mapa_iniciar_refresh_background': start,
            '_mapa_atualizar_fontes_operacionais': collect,
            '_mapa_filtrar_payload_leitura': lambda payload: payload,
        }
        route = load_function('api_mapa_dados', namespace)
        for age, busy, expected in ((239, False, 'fresh'), (240, False, 'fresh'),
                                    (241, False, 'refreshing'), (241, True, 'stale_refreshing')):
            with self.subTest(age=age, busy=busy):
                snapshot = self.repo.read()
                snapshot.payload['atualizado_em'] = (now - timedelta(seconds=age)).isoformat()
                self.repo.save(snapshot.payload, expected_revision=snapshot.revision)
                start.reset_mock()
                start.return_value = not busy
                with patch.object(firewall_refresh, 'datetime', clock), self.app.test_request_context('/api/mapa/dados'):
                    result = route().get_json()
                self.assertEqual(result['cache_status'], expected)
                self.assertEqual(result['cache_atualizado_em'], 'unchanged-map-time')
                self.assertEqual(start.call_count, int(age > 240))
        collect.assert_not_called()
        self.ns['FortiManagerClient'].assert_not_called()
        self.assertEqual(cached, {'regionais': [], 'cache_atualizado_em': 'unchanged-map-time'})

    def test_firewall_deadline_failure_does_not_hide_sql_error_or_start_collection(self):
        from services import firewall_refresh
        self.db.row = None
        with self.assertRaises(FirewallObservationError):
            firewall_refresh.collection_due()
        self.ns['FortiManagerClient'].assert_not_called()

    def test_deadline_and_map_projection_share_one_sql_snapshot_per_request(self):
        from services import firewall_refresh
        with patch.object(self.repo, 'read_published', wraps=self.repo.read_published) as read:
            with self.app.test_request_context('/api/mapa/dados'):
                firewall_refresh.collection_due()
                projected = firewall_reader.project_primary_groups(self.original['firewalls_por_regional'])
            self.assertEqual(read.call_count, 1)
        self.assertEqual(projected['REG_TEST'][0]['serial'], 'PRIVATE_SERIAL')
        self.ns['FortiManagerClient'].assert_not_called()

    def test_legacy_collection_still_publishes_json_and_enqueues_old_mirror(self):
        self.config.unlink()
        self.required.unlink()
        self.source.write_text(json.dumps(self.original))
        result = self.collect()
        self.assertTrue(result['success'])
        self.assertEqual(json.loads(self.source.read_text(encoding='utf-8')), result)
        self.assertEqual(self.repo.read().revision, 1)
        self.enqueue.assert_called_once()

    def test_unversioned_sql_write_is_rejected(self):
        with self.assertRaises(FirewallObservationError):
            self.ns['_salvar_cache_dashboard']('firewalls', self.original)
        self.assertEqual(self.repo.read().revision, 1)


if __name__ == '__main__':
    unittest.main()
