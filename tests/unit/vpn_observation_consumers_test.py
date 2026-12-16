import ast
from copy import deepcopy
from datetime import datetime
import json
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import Mock, patch

from flask import Flask, jsonify
from services import vpn_observation_storage as storage, fortimanager_vpn_reader as reader
from services.vpn_observation_repository import ObservationSnapshot, VPNObservationError
from tests.unit.vpn_observation_source_test import group, record
from tests.unit.vpn_manager_only_test import load_function

ROOT = Path(__file__).resolve().parents[2]


def isolated_operational_state():
    tree = ast.parse((ROOT / 'operational_state.py').read_text(encoding='utf-8'))
    tree.body = [node for node in tree.body if not isinstance(node, ast.ImportFrom) or node.module != 'config']
    namespace = {'PROJECT_ROOT': ROOT}
    exec(compile(tree, 'operational_state.py', 'exec'), namespace)
    return namespace


class VPNObservationConsumersTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(storage, 'enabled', return_value=True))
        self.repo = Mock()
        self.payload = group([record(tunel='CURRENT', regional='REG_A', status='offline'),
                              record(tunel='UNBOUND', regional='SEM_REGIONAL')])
        self.repo.read.return_value = ObservationSnapshot(12, self.payload)
        self.repo.read_published.return_value = ObservationSnapshot(12, self.payload)
        self.repo.save.side_effect = lambda data, **kw: ObservationSnapshot(13, data)
        self.enterContext(patch.object(storage, 'VPNObservationRepository', return_value=self.repo))
        self.legacy = isolated_operational_state()

    def test_shared_file_writers_preserve_other_groups_without_recreating_native_vpn_group(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as directory:
            path = Path(directory) / 'state.json'
            self.enterContext(patch.object(storage, 'SOURCE_PATH', path))
            original = {'version': 1, 'groups': {'vpns': {'records': [{'tunel': 'STALE'}]},
                'links': {'records': [{'nome': 'UNCHANGED_LINK'}]}}}
            path.write_text(json.dumps(original))
            self.legacy['publish_group_records']('aps', [{'nome': 'AP'}], path=path)
            written = json.loads(path.read_text())
            self.assertNotIn('vpns', written['groups'])
            self.assertEqual(written['groups']['links'], original['groups']['links'])
            with patch.dict(self.legacy, {'_publish_vpn_shadow': Mock(side_effect=AssertionError('No legacy shadow'))}):
                self.legacy['publish_map_snapshot']({'regionais': [{'codigo': 'REG_A',
                    'links': [{'nome': 'LINK'}], 'vpns': [{'tunel': 'STALE_MAP'}]}]}, path=path)
            written = json.loads(path.read_text())
            self.assertNotIn('vpns', written['groups'])
            self.assertEqual(written['groups']['links']['records'][0]['nome'], 'LINK')
            # Cached map presentation can contain VPNs, but never supplies native evidence.
            self.assertEqual(self.legacy['records_for']('vpns', path=path), self.payload['records'])
            token = storage.begin()
            before = path.read_bytes()
            self.legacy['publish_group_records']('vpns', self.payload['records'], source='vpn_manual',
                                                path=path, publication=token)
            self.assertEqual(path.read_bytes(), before)
            with self.assertRaises(VPNObservationError):
                self.legacy['publish_group_records']('vpns', self.payload['records'], path=path)

    def manual(self, result, *, failure=None):
        events = []
        self.repo.read.side_effect = lambda: (events.append('revision'), ObservationSnapshot(12, self.payload))[1]
        collect = Mock(side_effect=lambda: (events.append('collection'), result)[1])
        namespace = {'load_operational_state': Mock(side_effect=AssertionError('No local VPN source')),
            '_obter_vpns_operacionais': collect, 'gerenciador_regionais': Mock(),
            '_prepare_vpn_operational_records': lambda records: records,
            'publish_group_records': self.legacy['publish_group_records']}
        function = load_function('_collect_and_publish_vpns', namespace)
        if failure:
            self.repo.save.side_effect = failure
        self.enterContext(patch.object(storage, 'selected', return_value=True))
        return function, events, collect

    def test_explicit_refresh_takes_revision_before_collection_and_propagates_cas_conflict(self):
        result = {'success': True, 'source': 'fortimanager_proxy', 'vpns': self.payload['records']}
        function, events, collect = self.manual(result)
        self.assertTrue(function()['success'])
        self.assertEqual(events, ['revision', 'collection'])
        self.assertEqual(self.repo.save.call_args.kwargs['expected_revision'], 12)
        function, events, collect = self.manual(result, failure=VPNObservationError('conflito'))
        with self.assertRaises(VPNObservationError):
            function()
        self.assertEqual(events, ['revision', 'collection'])

    def test_failed_collection_preserves_sql_and_never_publishes_empty_inventory(self):
        function, events, collect = self.manual({'success': False, 'message': 'Unavailable'})
        self.assertFalse(function()['success'])
        self.repo.save.assert_not_called()
        self.assertEqual(events, ['revision', 'collection'])

    def test_legacy_mirror_worker_is_disabled_when_primary_backend_is_selected(self):
        from services import operational_fortimanager_vpns as shadow
        with patch.dict('os.environ', COMPUTERNAME='RIGEL'), patch.object(shadow, 'shadow_enabled') as flag:
            self.assertFalse(shadow.automatic_enabled())
        flag.assert_not_called()

    def test_readers_ignore_stale_json_selection_and_do_not_trigger_network_collection(self):
        function = load_function('_fresh_vpn_operational_records', {
            'load_operational_state': Mock(side_effect=AssertionError('No local read'))})
        self.assertEqual(function(), self.payload['records'])
        function = load_function('_fresh_operational_records', {
            'has_request_context': lambda: False,
            'load_operational_state': Mock(side_effect=AssertionError('No local read'))})
        stale = {'groups': {'vpns': {'records': [{'tunel': 'STALE'}]}}}
        self.assertEqual(function('vpns', state=stale, regional='REG_A'), self.payload['records'][:1])
        with patch.object(reader, '_batch_snapshot', side_effect=AssertionError('No optional mirror fallback')):
            self.assertEqual(reader.project_records(self.payload['records']), self.payload['records'])
        with self.assertRaises(VPNObservationError):
            reader.project_records([record(tunel='STALE', regional='REG_A')])

    def regional_fixture(self):
        from tests.unit.server_observation_regionals_view_test import ServerObservationRegionalsViewTest, functions
        fixture = ServerObservationRegionalsViewTest()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        namespace = fixture.namespace
        namespace.update({'has_request_context': lambda: False, 'fortimanager_vpn_reader': reader,
            '_carregar_indice_regionais_vpn': lambda: [{'chave': code, 'nome_exibicao': code} for code in fixture.catalog],
            '_extrair_regional_vpn': lambda name: 'IGNORED_ALIAS',
            '_extrair_nome_exibicao_regional_vpn': lambda name: 'IGNORED_ALIAS',
            '_resolver_vinculo_regional_vpn': Mock(side_effect=AssertionError('No alias rebinding'))})
        functions({'_fresh_operational_records', '_agrupar_vpns_por_regional'}, namespace)
        return fixture, functions

    def test_real_regional_route_and_template_keep_52_cards_with_current_173_sql_vpns(self):
        fixture, functions = self.regional_fixture()
        payload = group([record(tunel='SQL_VPN_' + str(index), regional='REG_TEST_' + str(index % 52))
                         for index in range(172)] + [record(tunel='UNBOUND', regional='SEM_REGIONAL')])
        self.repo.read_published.return_value = ObservationSnapshot(12, payload)
        with fixture.app.test_request_context('/regionais'):
            html = fixture.namespace['listar_regionais']()
        self.assertIn('52 regionais cadastradas', html)
        self.assertEqual(sum(map(int, re.findall(r'data-total-vpns="(\d+)"', html))), 172)
        self.assertNotIn('UNBOUND', html)
        fixture.flash.assert_not_called()
        self.repo.read_published.assert_called_once()
        fixture.namespace['_resolver_vinculo_regional_vpn'].assert_not_called()

    def test_sql_failure_returns_http_error_without_rendering_zero_regionals(self):
        fixture, functions = self.regional_fixture()
        self.repo.read_published.side_effect = VPNObservationError('conflito')
        fixture.namespace['jsonify'] = jsonify
        functions({'vpn_observation_unavailable'}, fixture.namespace)
        fixture.app.register_error_handler(VPNObservationError, fixture.namespace['vpn_observation_unavailable'])
        fixture.app.add_url_rule('/regionais', view_func=fixture.namespace['listar_regionais'])
        response = fixture.app.test_client().get('/regionais')
        self.assertEqual(response.status_code, 409)
        self.assertFalse(response.get_json()['success'])
        self.assertNotIn('0 regionais cadastradas', response.get_data(as_text=True))
        fixture.flash.assert_not_called()

    def test_primary_vpn_page_never_collects_on_get_even_with_empty_group(self):
        collect = Mock(side_effect=AssertionError('No collection on GET'))
        namespace = {'_fresh_vpn_operational_records': lambda: deepcopy(self.payload['records']),
            '_collect_and_publish_vpns': collect, '_current_user_groups': lambda: [],
            '_available_regional_codes': lambda: ['REG_A'], 'filter_records': lambda rows, *a, **kw: rows,
            'datetime': datetime, 'render_template': lambda name, **kw: kw,
            '_agrupar_vpns_por_regional': lambda rows: {'vpns_por_regional': {}, 'regionais': [],
                'regionais_com_offline': [], 'total_regionais': 0, 'regionais_sem_offline': 0}}
        page = load_function('vpn_ipsec', namespace)
        self.assertEqual(page()['vpn_total'], 2)
        namespace['_fresh_vpn_operational_records'] = lambda: []
        self.assertEqual(page()['vpn_total'], 0)
        collect.assert_not_called()
        namespace['_fresh_vpn_operational_records'] = Mock(side_effect=VPNObservationError())
        with self.assertRaises(VPNObservationError):
            page()

    def test_cached_map_and_neural_export_replace_stale_vpns_with_scoped_sql_without_collecting(self):
        from tests.unit.fortimanager_vpn_map_reader_test import VPNMapReaderTest
        fixture = VPNMapReaderTest()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        cached = fixture.payload([fixture.older_record()])
        before = deepcopy(cached)
        result = fixture.project(cached)
        self.assertEqual(cached, before)
        self.assertEqual([row['tunel'] for row in result['regionais'][0]['vpns']], ['CURRENT'])
        self.assertEqual(result['regionais'][0]['totais']['vpns_offline'], 1)
        self.assertEqual([row['tunel'] for row in result['unmapped']['vpns']], ['UNBOUND'])
        response, collect, start, save, _ = fixture.route(cached)
        collect.assert_not_called()
        start.assert_not_called()
        save.assert_not_called()
        self.assertEqual(response['regionais'][0]['vpns'][0]['tunel'], 'CURRENT')
        for surface in ('fluxo_neural', 'exportacao_fluxo_neural'):
            neural = fixture.neural_payload(surface=surface)
            self.assertIn('CURRENT', json.dumps(neural))
        fixture.scope = {'allowed': {'REG_B'}, 'corporate': False, 'full_view': False}
        denied = fixture.project(cached)
        self.assertEqual(denied['regionais'], [])
        self.assertEqual(denied['unmapped']['vpns'], [])


if __name__ == '__main__':
    unittest.main()
