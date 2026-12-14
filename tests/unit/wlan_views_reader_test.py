"""WLAN pilot validates native configuration after RBAC without changing SSID/runtime views."""

from copy import deepcopy
from datetime import datetime
from io import BytesIO
import importlib.util
import sys
import types
import unittest
from unittest.mock import MagicMock, patch

from openpyxl import load_workbook

from fluxo_neural import build_neural_flow_payload, build_neural_export_rows, build_neural_xlsx
from services import wlan_reader as reader
from services.map_wifi_overlay import overlay_wifi_networks
from tests.unit import wlan_reader_test as fixtures
from tests.unit.operational_wlan_shadow_test import REGIONS
from tests.unit.vpn_manager_only_test import load_function


class WlanViewsReaderTest(unittest.TestCase):
    setUp = fixtures.WlanReaderTest.setUp
    prepare = fixtures.WlanReaderTest.prepare
    enable = fixtures.WlanReaderTest.enable
    load = fixtures.WlanReaderTest.load

    def source(self):
        source = deepcopy(self.native)
        source['sites'][0]['redes_wifi'] = [{'nome': 'RUNTIME_VIEW', 'ativo': True, 'rede': 'VLAN 10',
                                           'bandas': ['5g'], 'transmissao': ['AP_VIEW']}]
        denied = deepcopy(source['sites'][0])
        denied.update(id='DENIED_SITE', nome='OTHER_SITE')
        source['sites'].append(denied)
        return source

    def resolve(self, regions, label):
        return {'V021_BAHIA': 'REG_BAHIA', 'OTHER_SITE': 'REG_OTHER', 'API_TESTE': 'REG_BAHIA'}.get(label)

    def map_namespace(self, source):
        spec = importlib.util.spec_from_file_location('_wlan_map_scope', reader.ROOT / 'regional_access.py')
        access = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {'config': types.SimpleNamespace(PROJECT_ROOT=self.config.parent)}):
            spec.loader.exec_module(access)
        access.access_scope = lambda *args: {'allowed': {'REG_BAHIA'}, 'corporate': False, 'full_view': False}
        namespace = {
            '_MAPA_REGIONAL_ESTADOS': {},
            '_current_user_groups': lambda: [], '_available_regional_codes': lambda: ['REG_BAHIA', 'REG_OTHER'],
            'filter_map_payload': access.filter_map_payload,
            '_mapa_projetar_switches_leitura': lambda payload, **kwargs: False,
            '_mapa_projetar_links_leitura': lambda payload, **kwargs: False,
            '_mapa_projetar_antenas_leitura': lambda payload, **kwargs: set(),
            '_mapa_projetar_firewalls_leitura': lambda payload, **kwargs: None,
            '_mapa_recalcular_regionais': MagicMock(), 'load_data': MagicMock(return_value=source),
            '_mapa_encontrar_regional_unifi': self.resolve,
            'fortimanager_vpn_reader': types.SimpleNamespace(project_records=lambda records, **kwargs: deepcopy(records)),
        }
        load_function('_mapa_criar_regional', namespace)
        project = load_function('_mapa_filtrar_payload_leitura', namespace)
        return namespace, project, access

    def payload(self, namespace):
        regions = []
        for code in ('REG_BAHIA', 'REG_OTHER'):
            region = namespace['_mapa_criar_regional'](code)
            region['redes_wifi'] = [{'nome': 'CACHED_MERGE', 'status': 'online', 'transmissao': ['OLD_AP']}]
            region['totais']['redes_wifi'] = 1
            regions.append(region)
        return {'regionais': regions, 'unmapped': {'redes_wifi': [], 'vpns': []},
                'cache_atualizado_em': 'original-map-clock', 'cache_idade_segundos': 200}

    def test_page_detail_and_cards_validate_only_explicit_native_site_ids_within_scope(self):
        self.load()
        source = self.source()
        hidden = deepcopy(source['sites'][0])
        hidden['nome'] = 'API_TESTE'
        source['sites'].append(hidden)
        before = deepcopy(source)
        namespace = {'_mapa_encontrar_regional_unifi': self.resolve}
        helper = load_function('_projetar_antenas_pagina', namespace)
        regions = {**REGIONS['regionais'], 'REG_OTHER': {'nome': 'Other'}}
        for surface, scope in (('antenas', {'regional_scopes': ['REG_BAHIA']}),
                               ('detalhe_regional', {'regional_scope': 'REG_BAHIA'}),
                               ('regionais', {'regional_scopes': ['REG_BAHIA']})):
            with patch.object(reader, '_project_sites', wraps=reader._project_sites) as project, \
                    patch.object(reader, 'fetch_snapshot') as fetch:
                self.assertEqual(helper(source, regions, audit_surface=surface, **scope), before)
            fetch.assert_not_called()
            project.assert_called_once()
            self.assertEqual([site['id'] for site in project.call_args.args[0]], ['site1'])
            self.assertEqual(reader.read_audit_snapshot()['por_superficie'][surface]['fontes']['postgresql'], 1)
        self.assertEqual(source, before)

    def test_map_filters_access_before_validation_and_does_not_validate_cached_merged_ssids(self):
        self.load()
        source = self.source()
        namespace, project, access = self.map_namespace(source)
        payload = self.payload(namespace)
        before = deepcopy(payload)
        with patch.object(reader, '_project_sites', wraps=reader._project_sites) as validate, \
                patch.object(reader, 'fetch_snapshot') as fetch:
            result = project(payload)
        fetch.assert_not_called()
        self.assertEqual(result, access.filter_map_payload(before, [], []))
        self.assertEqual(payload, before)
        self.assertEqual([site['id'] for site in validate.call_args.args[0]], ['site1'])
        namespace['load_data'].assert_called_once_with('unifi')
        namespace['_mapa_recalcular_regionais'].assert_not_called()
        self.assertEqual(result['regionais'][0]['redes_wifi'][0]['nome'], 'CACHED_MERGE')

    def test_denied_empty_protected_and_disabled_map_never_load_configuration(self):
        self.load()
        namespace, project, _ = self.map_namespace(self.source())
        for mode in ('denied', 'empty', 'maintenance', 'inactive', 'disabled'):
            payload = self.payload(namespace)
            if mode == 'denied':
                payload['regionais'] = payload['regionais'][1:]
            elif mode == 'empty':
                payload['regionais'] = []
            elif mode == 'maintenance':
                payload['regionais'][0]['em_manutencao'] = True
            elif mode == 'inactive':
                payload['regionais'][0]['ativo'] = False
            else:
                self.config.write_text('{"enabled":false}')
            with patch.object(reader, 'project_sites') as validate:
                project(payload)
            validate.assert_not_called()
        namespace['load_data'].assert_not_called()

    def test_neural_and_xlsx_keep_runtime_transmission_separate_from_sql_configuration(self):
        self.load()
        source = self.source()
        namespace, project, _ = self.map_namespace(source)
        payload = self.payload(namespace)
        for surface in ('fluxo_neural', 'exportacao_fluxo_neural'):
            before = deepcopy(payload)
            start, save = MagicMock(), MagicMock()
            function = load_function('_fluxo_neural_payload_atual', {
                '_mapa_carregar_cache': lambda: (deepcopy(payload), 0),
                '_mapa_cache_esta_fresco': lambda age: True, '_mapa_iniciar_refresh_background': start,
                '_mapa_sincronizar_manutencoes_payload': MagicMock(), '_mapa_salvar_cache': save,
                'PROJECT_ROOT': self.config.parent, '_MAPA_CACHE_FILE': self.config.parent / 'missing.json',
                '_filtrar_antenas_unifi_ocultas': lambda data: data, 'load_data': lambda group: deepcopy(source),
                '_mapa_encontrar_regional_unifi': self.resolve, 'overlay_wifi_networks': overlay_wifi_networks,
                '_mapa_filtrar_payload_leitura': project, 'build_neural_flow_payload': build_neural_flow_payload,
            })
            result = function(audit_surface=surface)
            rows = build_neural_export_rows(result, device_type='redes_wifi')
            self.assertEqual(len(rows), 1)
            self.assertIn('RUNTIME_VIEW', repr(rows))
            self.assertIn('AP_VIEW', repr(rows))
            self.assertNotIn('SSID_PRIVATE', repr(rows))
            self.assertNotIn('SECRET', repr(rows))
            workbook = load_workbook(BytesIO(build_neural_xlsx(rows)))
            self.assertEqual(workbook.active.max_row, 2)
            workbook.close()
            self.assertEqual(payload, before)
            self.assertEqual(reader.read_audit_snapshot()['por_superficie'][surface]['fontes']['postgresql'], 1)
            start.assert_not_called()
            save.assert_not_called()

    def test_cache_failure_or_validator_failure_preserves_original_map_response(self):
        self.load()
        namespace, project, access = self.map_namespace(self.source())
        payload = self.payload(namespace)
        expected = access.filter_map_payload(payload, [], [])
        namespace['load_data'].side_effect = OSError('SECRET')
        self.assertEqual(project(payload), expected)
        namespace['load_data'].side_effect = None
        with patch.object(reader, 'validate_catalog', side_effect=RuntimeError('SECRET')):
            self.assertEqual(project(payload), expected)

    def test_startup_hook_is_optional_and_has_no_sql_or_bootstrap_calls(self):
        import ast
        tree = ast.parse((reader.ROOT / 'run_web_service.py').read_text(encoding='utf-8'))
        imports = [node for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)
                   and node.module == 'services.wlan_reader']
        self.assertEqual(len(imports), 1)
        self.assertEqual([(name.name, name.asname) for name in imports[0].names], [('start_reader', 'start_wlan_reader')])
        self.assertTrue(any(isinstance(node, ast.Try) and imports[0] in node.body for node in ast.walk(tree)))


if __name__ == '__main__':
    unittest.main()
