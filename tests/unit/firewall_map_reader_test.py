"""Map, neural and XLSX validate scoped firewall evidence without rewriting cache or alerts."""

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
from scripts.database import audit_firewall_reader as audit
from services import firewall_reader as reader
from services.firewall_licenses import license_alert_flags
from tests.unit import firewall_reader_test as fixtures
from tests.unit.vpn_manager_only_test import load_function


ROOT = Path(__file__).resolve().parents[2]


class FirewallMapReaderTest(unittest.TestCase):
    prepare = fixtures.FirewallReaderTest.prepare
    enable = fixtures.FirewallReaderTest.enable
    load = fixtures.FirewallReaderTest.load

    def setUp(self):
        fixtures.FirewallReaderTest.setUp(self)
        spec = importlib.util.spec_from_file_location('_firewall_map_scope', ROOT / 'regional_access.py')
        self.access = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {'config': types.SimpleNamespace(PROJECT_ROOT=self.config.parent)}):
            spec.loader.exec_module(self.access)
        self.scope = {'allowed': {'REG_PRIVATE', 'REG_DENIED'}, 'corporate': True, 'full_view': True}
        scope = patch.object(self.access, 'access_scope', side_effect=lambda *args: self.scope)
        scope.start()
        self.addCleanup(scope.stop)
        self.namespace = {
            'license_alert_flags': license_alert_flags, '_FIREWALL_ALERTA_DIAS': 60,
            '_MAPA_REGIONAL_ESTADOS': {}, '_current_user_groups': lambda: ['synthetic'],
            '_available_regional_codes': lambda: ['REG_PRIVATE', 'REG_DENIED'],
            'filter_map_payload': self.access.filter_map_payload,
            '_mapa_projetar_switches_leitura': lambda payload, **kwargs: False,
            '_mapa_projetar_links_leitura': lambda payload, **kwargs: False,
            '_mapa_projetar_antenas_leitura': lambda payload, **kwargs: None,
            'fortimanager_vpn_reader': types.SimpleNamespace(
                project_records=lambda records, **kwargs: deepcopy(records)),
        }
        for name in ('_mapa_criar_regional', '_mapa_adicionar_alerta', '_mapa_recalcular_regionais',
                     '_mapa_projetar_firewalls_leitura', '_mapa_filtrar_payload_leitura'):
            load_function(name, self.namespace)
        self.recalculate = self.namespace['_mapa_recalcular_regionais']
        self.project = self.namespace['_mapa_filtrar_payload_leitura']

    def map_payload(self, records=None):
        regional = self.namespace['_mapa_criar_regional']('REG_PRIVATE')
        regional['firewalls'] = deepcopy([self.record] if records is None else records)
        regional['links'] = [{'nome': 'WAN', 'status': 'online'}]
        regional['ultima_atualizacao_mapa'] = 'original-regional-time'
        self.recalculate({'REG_PRIVATE': regional})
        return {
            'regionais': [regional], 'unmapped': {'firewalls': [], 'vpns': []},
            'cache_status': 'stale_refreshing', 'cache_idade_segundos': 600,
            'cache_atualizado_em': 'original-cache-time', 'fontes': {'atualizado_em': 'original-source-time'},
        }

    def older(self):
        return dict(self.record, ultima_verificacao='2026-12-08T13:58:00')

    def route(self, cached, *, age=0, refresh=False, fail=False):
        collect, start = MagicMock(), MagicMock(return_value=True)
        if fail:
            start.side_effect = RuntimeError('synthetic')
        built = self.map_payload([self.older()])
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

    def assert_unchanged(self, payload, *, surface='mapa'):
        before = deepcopy(payload)
        result = self.project(payload, audit_surface=surface)
        self.assertEqual(payload, before)
        self.assertEqual(result, self.access.filter_map_payload(before, [], []))
        return result

    def test_concordant_evidence_validates_without_recalculation_source_mutation_or_sql(self):
        self.load()
        with patch.dict(self.namespace, {'_mapa_recalcular_regionais': MagicMock()}) as namespace, \
                patch.object(reader, 'fetch_snapshot') as fetch:
            self.assert_unchanged(self.map_payload())
            namespace['_mapa_recalcular_regionais'].reset_mock()
            self.assert_unchanged(self.map_payload())
            # Payload construction recalculates, but read projection never does.
            self.assertEqual(namespace['_mapa_recalcular_regionais'].call_count, 0)
        fetch.assert_not_called()
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['mapa']['fontes']['postgresql'], 2)

    def test_denied_empty_unmapped_and_parent_maintenance_do_not_access_memory(self):
        self.load()
        self.scope = {'allowed': {'REG_DENIED'}, 'corporate': False, 'full_view': False}
        with patch.object(reader, '_batch_snapshot') as snapshot:
            self.assertEqual(self.project(self.map_payload())['regionais'], [])
        snapshot.assert_not_called()
        self.scope = {'allowed': {'REG_PRIVATE'}, 'corporate': True, 'full_view': True}
        for changes in ({'em_manutencao': True}, {'ativo': False}, {'status': 'maintenance'}, {'status': 'inativo'}):
            payload = self.map_payload()
            payload['regionais'][0].update(changes)
            with patch.object(reader, '_batch_snapshot') as snapshot:
                self.assert_unchanged(payload)
            snapshot.assert_not_called()
        payload = self.map_payload([])
        payload['unmapped']['firewalls'] = [deepcopy(self.record)]
        with patch.object(reader, '_batch_snapshot') as snapshot:
            self.assert_unchanged(payload)
        snapshot.assert_not_called()

    def test_exact_parent_binding_requires_serial_not_shared_name_or_ip(self):
        self.load()
        records = [deepcopy(self.record), dict(self.record, serial='OTHER'),
                   dict(self.record, regional='REG_DENIED'), dict(self.record, codigo_regional='REG_DENIED')]
        with patch.object(reader, 'enabled', return_value=True) as enabled:
            result = self.assert_unchanged(self.map_payload(records))
        enabled.assert_called_once_with()
        self.assertEqual(len(result['regionais'][0]['firewalls']), 4)
        self.assertNotIn('regional', result['regionais'][0]['firewalls'][0])
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['mapa']['fontes'],
                         {'postgresql': 1, 'cache_local': 3})

    def test_protection_different_attempt_and_license_conflicts_remain_local(self):
        self.load()
        for changes in ({'ativo': False}, {'em_manutencao': True}, {'status': 'maintenance'},
                        {'status_disponibilidade': 'offline'}, {'firmware': 'OTHER'},
                        {'ultima_verificacao': '2026-12-08T13:58:00'},
                        {'ultima_verificacao': '2026-12-08T14:00:00'},
                        {'licencas': [dict(self.record['licencas'][0], dias_restantes=37)]}):
            self.assert_unchanged(self.map_payload([dict(self.record, **changes)]))
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['mapa']['fontes']['postgresql'], 0)

    def test_derived_status_and_native_license_deadlines_stay_identical(self):
        for days, expiry, previous in ((0, '2026-12-08', False), (-1, '2026-12-07', False),
                                       (37, '2027-01-14', False), (0, None, False),
                                       (0, '2026-12-08', True)):
            self.record['status'] = 'online'
            self.record['licencas'][0].update(
                dias_restantes=days, expiracao=expiry, dados_anteriores=previous,
                ultima_coleta_valida='2026-12-01T10:00:00-03:00' if previous else None)
            self.record['licencas'][0].update(license_alert_flags(self.record['licencas'][0]))
            self.prepare()
            self.load()
            self.assert_unchanged(self.map_payload([dict(self.record, status='warning')]))
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['mapa']['fontes']['postgresql'], 5)

    def test_concordant_offline_evidence_preserves_existing_regional_alert(self):
        self.record.update(status='offline', status_disponibilidade='offline')
        self.prepare()
        self.load()
        result = self.assert_unchanged(self.map_payload())
        self.assertTrue(result['regionais'][0]['alertas'])
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['mapa']['fontes']['postgresql'], 1)

    def test_primary_status_change_recalculates_alerts_and_totals_without_other_changes(self):
        from services import firewall_observation_storage as storage
        for old, new in (('offline', 'online'), ('online', 'offline')):
            with self.subTest(old=old, new=new):
                cached = self.map_payload([dict(self.record, status=old, status_disponibilidade=old)])
                before = deepcopy(cached)
                latest = dict(self.record, status=new, status_disponibilidade=new, licencas=[])
                snapshot = types.SimpleNamespace(payload={'firewalls_por_regional': {'REG_PRIVATE': [latest]}})
                with patch.object(storage, 'enabled', return_value=True), \
                        patch.object(storage, 'read', return_value=snapshot) as read:
                    result = self.project(cached)
                regional = result['regionais'][0]
                self.assertEqual(regional['firewalls'][0]['status_disponibilidade'], new)
                self.assertEqual(regional['totais']['firewalls_alerta'], int(new == 'offline'))
                self.assertEqual(regional['totais']['firewalls_ok'], int(new == 'online'))
                self.assertEqual(bool(regional['alertas']), new == 'offline')
                self.assertEqual(regional['status'] == 'ok', new == 'online')
                self.assertEqual(result['resumo']['firewalls_alerta'], int(new == 'offline'))
                self.assertEqual(cached, before)
                self.assertEqual(result['cache_atualizado_em'], 'original-cache-time')
                read.assert_called_once_with(storage.SOURCE_PATH)

    def test_primary_projection_preserves_current_device_maintenance(self):
        from services import firewall_observation_storage as storage
        cached = self.map_payload([dict(self.record, status='maintenance',
                                       status_disponibilidade='maintenance', em_manutencao=True)])
        latest = dict(self.record, status='offline', status_disponibilidade='offline', licencas=[])
        snapshot = types.SimpleNamespace(payload={'firewalls_por_regional': {'REG_PRIVATE': [latest]}})
        with patch.object(storage, 'enabled', return_value=True), patch.object(storage, 'read', return_value=snapshot):
            result = self.project(cached)
        regional = result['regionais'][0]
        self.assertEqual(regional['firewalls'][0]['status'], 'maintenance')
        self.assertEqual(regional['totais']['firewalls_maintenance'], 1)
        self.assertEqual(regional['totais']['firewalls_alerta'], 0)

    def test_primary_membership_replaces_incomplete_map_without_crossing_regional_scope(self):
        from services import firewall_observation_storage as storage
        cached = self.map_payload([])
        before = deepcopy(cached)
        offline = dict(self.record, status='offline', status_disponibilidade='offline', licencas=[])
        source = {'REG_PRIVATE': [offline], 'REG_DENIED': [dict(offline, serial='DENIED')]}
        snapshot = types.SimpleNamespace(payload={'firewalls_por_regional': source})
        self.scope = {'allowed': {'REG_PRIVATE'}, 'corporate': False, 'full_view': False}
        with patch.object(storage, 'enabled', return_value=True), patch.object(storage, 'read', return_value=snapshot) as read:
            result = self.project(cached)
        self.assertEqual([r['codigo'] for r in result['regionais']], ['REG_PRIVATE'])
        regional = result['regionais'][0]
        self.assertEqual([f['serial'] for f in regional['firewalls']], [offline['serial']])
        self.assertEqual(regional['totais']['firewalls_alerta'], 1)
        self.assertEqual(result['resumo']['firewalls_alerta'], 1)
        self.assertTrue(any(a['descricao'] == 'firewall offline' for a in regional['alertas']))
        self.assertEqual(cached, before)
        read.assert_called_once_with(storage.SOURCE_PATH)

    def test_primary_replacement_removes_departed_device_and_its_cached_alert(self):
        from services import firewall_observation_storage as storage
        cached = self.map_payload([dict(self.record, status='offline', status_disponibilidade='offline')])
        new = dict(self.record, serial='REPLACEMENT', status='online', status_disponibilidade='online', licencas=[])
        snapshot = types.SimpleNamespace(payload={'firewalls_por_regional': {'REG_PRIVATE': [new]}})
        with patch.object(storage, 'enabled', return_value=True), patch.object(storage, 'read', return_value=snapshot):
            result = self.project(cached)
        self.assertEqual([f['serial'] for f in result['regionais'][0]['firewalls']], ['REPLACEMENT'])
        self.assertEqual(result['resumo']['firewalls_alerta'], 0)
        self.assertFalse(result['regionais'][0]['alertas'])

    def test_complete_membership_does_not_transfer_maintenance_to_a_different_serial(self):
        from services import firewall_observation_storage as storage
        cached = self.map_payload([dict(self.record, status='maintenance', em_manutencao=True)])
        new = dict(self.record, serial='REPLACEMENT', status='offline', status_disponibilidade='offline', licencas=[])
        snapshot = types.SimpleNamespace(payload={'firewalls_por_regional': {'REG_PRIVATE': [new]}})
        with patch.object(storage, 'enabled', return_value=True), patch.object(storage, 'read', return_value=snapshot):
            result = self.project(cached)
        self.assertEqual(result['resumo']['firewalls_alerta'], 1)
        self.assertEqual(result['regionais'][0]['totais']['firewalls_maintenance'], 0)

    def test_disabled_expired_and_failed_validation_preserve_response(self):
        for mode in ('disabled', 'expired', 'failed'):
            self.load()
            if mode == 'disabled':
                self.config.write_text('{"enabled":false}')
            with patch.object(reader, 'monotonic', return_value=111 if mode == 'expired' else 100), \
                    patch.object(reader, 'fetch_snapshot') as fetch:
                if mode == 'failed':
                    with patch.object(reader, 'project_records', side_effect=RuntimeError('SECRET')):
                        self.assert_unchanged(self.map_payload())
                else:
                    self.assert_unchanged(self.map_payload())
            fetch.assert_not_called()

    def test_cached_map_paths_preserve_refresh_and_do_not_collect_or_save(self):
        self.load()
        for age, refresh, fail, status in ((0, False, False, 'fresh'), (600, False, False, 'refreshing'),
                                          (0, True, False, 'refreshing'), (600, False, True, 'stale_error')):
            payload = self.map_payload()
            result, collect, start, save, _ = self.route(payload, age=age, refresh=refresh, fail=fail)
            self.assertEqual(result['cache_status'], status)
            self.assertEqual(result['regionais'][0]['firewalls'], payload['regionais'][0]['firewalls'])
            collect.assert_not_called()
            save.assert_not_called()
            self.assertEqual(start.call_count, int(refresh or age > 300))

    def test_initial_build_is_saved_before_concordance_validation(self):
        self.load()
        with patch.object(reader, 'project_records', wraps=reader.project_records) as project:
            result, collect, start, save, built = self.route(None)
        collect.assert_called_once_with()
        start.assert_not_called()
        save.assert_called_once_with(built)
        project.assert_called_once()
        self.assertEqual(result['regionais'][0]['firewalls'], built['regionais'][0]['firewalls'])
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['mapa']['fontes']['postgresql'], 0)

    def test_neural_and_real_xlsx_keep_firmware_availability_and_export_whitelist(self):
        self.load()
        for surface in ('fluxo_neural', 'exportacao_fluxo_neural'):
            payload = self.map_payload([dict(self.record, credential_ref='SECRET_CREDENTIAL')])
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
            expected = build_neural_flow_payload(self.access.filter_map_payload(payload, [], []))
            self.assertEqual(result['dispositivos'], expected['dispositivos'])
            self.assertEqual(result['regionais'], expected['regionais'])
            self.assertEqual(result['cache_idade_segundos'], 600)
            self.assertEqual(result['inventario_wifi'], {})
            rows = build_neural_export_rows(result, device_type='firewalls')
            workbook = load_workbook(BytesIO(build_neural_xlsx(rows)))
            self.assertEqual(workbook.active.max_row, 2)
            self.assertIn('7.4.13', repr(rows))
            self.assertNotIn('SECRET_CREDENTIAL', repr(rows))
            self.assertNotIn('SECRET_PRIVATE', repr(rows))
            workbook.close()
            self.assertEqual(reader.read_audit_snapshot()['por_superficie'][surface]['fontes']['postgresql'], 1)

    def test_export_route_preserves_type_regional_and_search_filters(self):
        projected, build_rows = MagicMock(return_value={}), MagicMock(return_value=[])
        response = types.SimpleNamespace(headers={})
        function = load_function('api_fluxo_neural_exportar_xlsx', {
            'request': types.SimpleNamespace(args={'regional': 'REG_PRIVATE', 'tipo': 'firewalls', 'busca': 'FW'}),
            '_fluxo_neural_payload_atual': projected, 'build_neural_export_rows': build_rows,
            'build_neural_xlsx': lambda rows: b'fixture', 'BytesIO': BytesIO, 'datetime': datetime,
            'send_file': lambda *args, **kwargs: response,
            'current_app': types.SimpleNamespace(logger=MagicMock()), 'jsonify': lambda value: value,
        })
        self.assertIs(function(), response)
        projected.assert_called_once_with(audit_surface='exportacao_fluxo_neural')
        build_rows.assert_called_once_with({}, regional_id='REG_PRIVATE', device_type='firewalls', query='FW')
        self.assertEqual(response.headers['Cache-Control'], 'no-store, max-age=0')

    def test_audit_reports_separate_aggregate_surfaces_without_identities_or_sql(self):
        self.load()
        for surface in ('mapa', 'fluxo_neural', 'exportacao_fluxo_neural'):
            self.assert_unchanged(self.map_payload(), surface=surface)
        reader._publish_status('leitura_preparada', 1)
        with patch.object(audit, 'datetime', wraps=datetime) as clock, patch.object(reader, 'fetch_snapshot') as fetch, \
                patch('sys.stdout', new_callable=io.StringIO) as output:
            clock.now.return_value = self.now
            self.assertEqual(audit.main([]), 0)
        fetch.assert_not_called()
        result = json.loads(output.getvalue())
        for surface in ('mapa', 'fluxo_neural', 'exportacao_fluxo_neural'):
            self.assertEqual(result['leituras_observadas']['por_superficie'][surface]['fontes']['postgresql'], 1)
        self.assertEqual(result['leituras_observadas']['fontes']['postgresql'], 0)
        for sensitive in ('PRIVATE', 'SECRET', self.record['ip']):
            self.assertNotIn(sensitive, output.getvalue())


if __name__ == '__main__':
    unittest.main()
