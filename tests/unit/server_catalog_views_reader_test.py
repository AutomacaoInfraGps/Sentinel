"""Real shared view helpers keep inventory reads scoped and connectivity independent."""

import ast
from copy import deepcopy
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from services import server_catalog_reader as reader
from services import server_connectivity
from tests.unit import server_catalog_reader_test as fixtures
from tests.unit import wlan_views_reader_test as map_fixtures
from tests.unit.vpn_manager_only_test import load_function


class ServerCatalogViewsReaderTest(unittest.TestCase):
    setUp = fixtures.ServerCatalogReaderTest.setUp
    prepare = fixtures.ServerCatalogReaderTest.prepare
    load = fixtures.ServerCatalogReaderTest.load
    record = fixtures.ServerCatalogReaderTest.record
    map_namespace = map_fixtures.WlanViewsReaderTest.map_namespace

    def resolve(self, regions, label):
        return None

    @property
    def config(self):
        return reader.CONFIG_PATH

    def test_inventory_filters_access_before_projection_and_strips_credentials(self):
        self.load()
        source = deepcopy(self.source)
        source['regionais']['REG_OTHER'] = deepcopy(source['regionais']['REG_A'])
        function = load_function('_inventario_servidores', {
            'gerenciador_regionais': SimpleNamespace(recarregar_regionais=lambda: source),
            '_display_regional_catalog': lambda: source['regionais'],
            '_current_user_groups': lambda: [],
            'can_access_regional': lambda groups, code, codes: code == 'REG_A',
            'server_connectivity': server_connectivity,
        })
        with patch.object(server_connectivity, 'project', side_effect=lambda record: dict(record)), \
                patch.object(reader, 'project_record', wraps=reader.project_record) as project, \
                patch.object(reader, 'fetch_snapshot') as fetch:
            result = function()
        self.assertEqual(len(result), 1)
        self.assertEqual(project.call_args.args[0]['regional'], 'REG_A')
        self.assertNotIn('senha', result[0])
        self.assertNotIn('usuario', result[0])
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['servidores']['fontes']['postgresql'], 1)
        fetch.assert_not_called()

    def test_cards_and_detail_share_metadata_projection_without_touching_observations(self):
        self.load()
        helper = load_function('_servidor_para_exibicao', {'server_connectivity': server_connectivity})
        record = self.record()
        record.update(status='warning', ultima_verificacao='newer-local', tempo_resposta=321)
        original = deepcopy(record)
        for surface in ('regionais', 'detalhe_regional'):
            with patch.object(server_connectivity, 'project', side_effect=lambda item, **kwargs: dict(item)):
                result = helper(record, 'REG_A', audit_surface=surface)
            self.assertEqual(result['ultima_verificacao'], 'newer-local')
            self.assertEqual(result['tempo_resposta'], 321)
            self.assertEqual(result['status'], 'warning')
            self.assertNotIn('senha', result)
            self.assertEqual(reader.read_audit_snapshot()['por_superficie'][surface]['fontes']['postgresql'], 1)
        self.assertEqual(record, original)

    def test_notifications_keep_existing_connectivity_reconciliation_and_event_clock(self):
        self.load()
        helper = load_function('_reconcile_notification_servers', {
            '_display_regional_catalog': lambda: self.source['regionais'],
            '_operational_record_is_newer': lambda *args: True,
        })
        record = dict(self.record(), regional='REG_A', changed_at='unchanged-event', ultima_verificacao='NEWER')
        with patch.object(server_connectivity, 'project', side_effect=lambda item, **kwargs: dict(item)) as connectivity:
            self.assertEqual(helper([record]), [record])
        self.assertEqual(connectivity.call_args.kwargs['audit_surface'], 'notificacoes')
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['notificacoes']['fontes']['postgresql'], 1)

    def map_setup(self):
        namespace, project, access = self.map_namespace({})
        payload = {'regionais': [], 'unmapped': {}, 'cache_atualizado_em': 'original-clock'}
        for code in ('REG_BAHIA', 'REG_OTHER'):
            region = namespace['_mapa_criar_regional'](code)
            region['servidores'] = [dict(self.record(), regional='REG_A' if code == 'REG_BAHIA' else 'REG_OTHER')]
            payload['regionais'].append(region)
        # The authorized native fixture uses REG_A; map access is independently scoped to REG_BAHIA.
        namespace['_current_user_groups'] = lambda: []
        access.access_scope = lambda *args: {'allowed': {'REG_A'}, 'corporate': False, 'full_view': False}
        namespace['_available_regional_codes'] = lambda: ['REG_A', 'REG_OTHER']
        payload['regionais'][0]['codigo'] = 'REG_A'
        return namespace, project, access, payload

    def test_map_neural_and_export_project_only_after_real_access_filter_and_never_rewrite_cache(self):
        self.load()
        namespace, project, access, payload = self.map_setup()
        before = deepcopy(payload)
        for surface in ('mapa', 'fluxo_neural', 'exportacao_fluxo_neural'):
            with patch('services.wlan_reader.enabled', return_value=False), \
                    patch('services.ap_radio_reader.enabled', return_value=False), \
                    patch.object(reader, 'project_record', wraps=reader.project_record) as metadata, \
                    patch.object(reader, 'fetch_snapshot') as fetch:
                result = project(payload, audit_surface=surface)
            self.assertEqual(result, access.filter_map_payload(before, [], []))
            self.assertEqual(metadata.call_count, 1)
            self.assertEqual(metadata.call_args.kwargs['regional'], 'REG_A')
            self.assertEqual(reader.read_audit_snapshot()['por_superficie'][surface]['fontes']['postgresql'], 1)
            fetch.assert_not_called()
        self.assertEqual(payload, before)
        namespace['_mapa_recalcular_regionais'].assert_not_called()

    def test_parent_maintenance_and_invalid_binding_are_not_adopted(self):
        self.load()
        _, project, _, payload = self.map_setup()
        payload['regionais'][0]['em_manutencao'] = True
        with patch('services.wlan_reader.enabled', return_value=False), \
                patch('services.ap_radio_reader.enabled', return_value=False), \
                patch.object(reader, 'project_record') as metadata:
            project(payload)
        metadata.assert_not_called()
        self.assertIsNone(reader._lookup(dict(self.record(), regional='REG_OTHER'), 'REG_A'))

    def test_optional_failure_keeps_existing_response_and_startup_is_guarded(self):
        self.load()
        helper = load_function('_servidor_para_exibicao', {'server_connectivity': server_connectivity})
        with patch.object(reader, 'project_record', side_effect=RuntimeError('PRIVATE')), \
                patch.object(server_connectivity, 'project', side_effect=lambda item, **kwargs: dict(item)):
            result = helper(self.record(), 'REG_A')
        self.assertEqual(result['nome'], self.record()['nome'])
        self.assertNotIn('senha', result)
        tree = ast.parse((reader.ROOT / 'run_web_service.py').read_text(encoding='utf-8'))
        imports = [node for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)
                   and node.module == 'services.server_catalog_reader']
        self.assertEqual(len(imports), 1)
        self.assertTrue(any(isinstance(node, ast.Try) and imports[0] in node.body for node in ast.walk(tree)))


if __name__ == '__main__':
    unittest.main()
