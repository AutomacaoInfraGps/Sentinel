"""Isolated real dashboard, launcher and web error paths; no operational dependencies."""

from contextlib import ExitStack
from copy import deepcopy
import io
import json
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, PropertyMock, patch, MagicMock

from flask import Flask, jsonify, request

import dashboard_security_sections as dashboard
from scripts.database import audit_link_postgres as audit
from services import regional_structure_storage as storage
from services.regional_structure_repository import RegionalStructureError, StructureSnapshot
from services.server_observation_repository import ServerObservationError
from services.switch_metadata_repository import SwitchMetadataError
from services.switch_observation_repository import SwitchObservationError
from tests.unit.regional_structure_consumers_test import load_function
from tests.unit import operational_link_postgres_audit_test as fixtures
from services.operational_link_postgres import prepare_link_snapshot, _row_digest


class RegionalFinalConsumersTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.source = self.root / 'estrutura_regionais.json'
        self.payload = {'regionais': {'REG_TEST': {'nome': 'Synthetic'}}}
        self.repo = Mock()
        self.repo.read.side_effect = lambda: StructureSnapshot(1, deepcopy(self.payload))
        stack = ExitStack()
        self.addCleanup(stack.close)
        for context in (patch.object(storage, 'enabled', return_value=True),
                        patch.object(storage, 'SOURCE_PATH', self.source),
                        patch.object(storage, 'RegionalStructureRepository', return_value=self.repo),
                        patch('core.secret_store.JsonSecretStore', side_effect=AssertionError('No vault'))):
            stack.enter_context(context)

    def test_security_dashboard_uses_one_sql_catalog_without_local_json_or_vault(self):
        with patch.object(Path, 'read_text', side_effect=AssertionError('No regional JSON')):
            self.assertEqual(dashboard._load_regional_info(self.root), self.payload['regionais'])
        self.repo.read.reset_mock()
        with patch.object(dashboard, '_load', return_value={}):
            dashboard.build_security_dashboard(self.root)
        self.repo.read.assert_called_once_with()

    def test_security_dashboard_does_not_treat_sql_failure_as_empty_catalog(self):
        self.source.write_text(json.dumps(self.payload), encoding='utf-8')
        self.repo.read.side_effect = RegionalStructureError()
        with self.assertRaises(RegionalStructureError):
            dashboard.build_security_dashboard(self.root)

    def test_explicit_empty_sql_catalog_does_not_adopt_historical_firewalls(self):
        self.payload['regionais'] = {}
        cache = {'firewalls_por_regional': {'REG_OLD': [{'nome': 'historical'}]}}
        with patch.object(dashboard, '_load', side_effect=lambda root, name: cache if name == 'firewalls' else {}):
            result = dashboard.build_security_dashboard(self.root)
        self.assertNotIn('historical', result['firewall_detail'])

    def test_launchers_do_not_depend_on_regional_json_or_resolve_credentials(self):
        for filename in ('iniciar_web.py', 'web/iniciar_web.py'):
            read = load_function(filename, 'verificar_configuracao', {'Path': Path})
            with patch.dict(sys.modules, {'config': SimpleNamespace(PROJECT_ROOT=self.root)}):
                result = read()
            self.assertTrue(result['regionais'])
            self.assertTrue(result['estrutura_hierarquica'])


class RegionalWebFailureTest(unittest.TestCase):
    def test_sync_persistence_conflict_is_not_retried_or_returned_as_collection_success(self):
        manager = Mock()
        manager.obter_regional.return_value = {'nome': 'Synthetic'}
        collect = Mock(side_effect=RegionalStructureError('conflito'))
        namespace = {'gerenciador_regionais': manager, 'RegionalStructureError': RegionalStructureError,
                     'jsonify': jsonify, '_obter_links_internet_exibicao': lambda info: [],
                     '_coletar_links_regional': collect}
        view = load_function('web_config.py', 'api_sincronizar_links_regional', namespace)
        handler = load_function('web_config.py', 'regional_structure_unavailable', {})
        app = Flask(__name__)
        app.register_error_handler(RegionalStructureError, handler)
        app.add_url_rule('/synthetic', view_func=lambda: view('REG_TEST'), methods=['POST'])
        response = app.test_client().post('/synthetic')
        self.assertEqual(response.status_code, 409)
        self.assertFalse(response.get_json()['success'])
        collect.assert_called_once()
        self.assertTrue(collect.call_args.kwargs['persist'])

    def test_actual_read_and_collection_routes_use_typed_http_failures(self):
        cases = (
            ('listar_regionais', ()), ('detalhar_regional', ('REG_TEST',)),
            ('listar_switches', ()), ('editar_regional', ('REG_TEST',)),
            ('novo_servidor_regional', ('REG_TEST',)), ('novo_link_regional', ('REG_TEST',)),
            ('editar_servidor_regional', ('REG_TEST', 's1')), ('editar_link_regional', ('REG_TEST', 'l1')),
            ('api_testar_servidor_regional', ('REG_TEST', 's1')),
            ('api_hardware_servidor', ('REG_TEST', 's1')),
            ('api_testar_todos_servidores', ('REG_TEST',)),
            ('api_testar_link_regional', ('REG_TEST', 'l1')),
            ('api_sincronizar_links_regional', ('REG_TEST',)),
            ('api_sincronizar_links_todas_regionais', ()), ('api_verificar_links', ()),
            ('api_obter_firewalls_licencas', ('REG_TEST',)), ('api_dashboard_hierarquico', ()),
        )
        for name, args in cases:
            for code, status in (('indisponivel', 503), ('conflito', 409)):
                with self.subTest(route=name, code=code):
                    error = RegionalStructureError(code)
                    error.args = ('PRIVATE DRIVER AND SECRET',)
                    manager = Mock()
                    for method in ('listar_regionais', 'obter_regional', 'obter_servidor', 'obter_link'):
                        getattr(manager, method).side_effect = error
                    type(manager).regionais = PropertyMock(side_effect=error)
                    namespace = {'gerenciador_regionais': manager, 'RegionalStructureError': RegionalStructureError,
                                 'ServerObservationError': ServerObservationError,
                                 'SwitchMetadataError': SwitchMetadataError, 'SwitchObservationError': SwitchObservationError,
                                 '_display_regional_catalog': Mock(side_effect=error),
                                 'jsonify': jsonify, 'request': request, 'time': time,
                                 '_background_async_requested': lambda: False,
                                 '_executar_sincronizacao_links_todas_regionais': Mock(side_effect=error),
                                 'dashboard_hierarquico': SimpleNamespace(coletar_dados_completos=Mock(side_effect=error))}
                    view = load_function('web_config.py', name, namespace)
                    handler = load_function('web_config.py', 'regional_structure_unavailable', {})
                    app = Flask(__name__)
                    app.register_error_handler(RegionalStructureError, handler)
                    app.add_url_rule('/synthetic', view_func=lambda: view(*args))
                    response = app.test_client().get('/synthetic')
                    self.assertEqual(response.status_code, status)
                    self.assertEqual(response.get_json()['code'], code)
                    self.assertNotIn('PRIVATE', response.get_data(as_text=True))


class LinkPrimaryDetailedAuditTest(unittest.TestCase):
    def setUp(self):
        self.current = fixtures.payload([fixtures.record(password={'credential_ref': 'synthetic/ref'})])
        publication = prepare_link_snapshot(self.current, fixtures.NOW)
        self.rows = [(*row, True) for row in publication.rows]
        self.markers = [(*row[:2], row[22], _row_digest(row)) for row in publication.rows]
        self.connection = MagicMock()
        self.connection.__enter__.return_value = self.connection
        self.cursor = self.connection.cursor.return_value.__enter__.return_value
        self.cursor.fetchone.return_value = (1, 7, self.current)
        self.cursor.fetchall.side_effect = [self.rows, self.markers]
        stack = ExitStack()
        self.addCleanup(stack.close)
        for context in (patch.dict('os.environ', {'COMPUTERNAME': 'RIGEL', 'SENTINEL_RUNTIME_MODE': 'production'}),
                        patch.object(storage, 'enabled', return_value=True),
                        patch.object(audit, '_identity'),
                        patch.object(audit, 'connect_collector', return_value=self.connection),
                        patch.object(Path, 'read_bytes', side_effect=AssertionError('No JSON')),
                        patch.object(audit, 'load_link_publication', side_effect=AssertionError('No checkpoint')),
                        patch('core.secret_store.JsonSecretStore', side_effect=AssertionError('No vault'))):
            stack.enter_context(context)

    def run_audit(self):
        with patch('sys.stdout', new_callable=io.StringIO) as output:
            code = audit.main([])
        return code, json.loads(output.getvalue())

    def test_real_audit_reads_one_sql_snapshot_without_legacy_artifacts(self):
        status, report = self.run_audit()
        self.assertEqual(status, 0)
        self.assertTrue(report['fontes_e_banco_capturados_atomicamente'])
        self.assertFalse(report['cadastro_json_lido'])
        self.assertEqual(report['links_atuais_confirmados_e_validados'], 1)
        self.assertEqual(report['revisao_catalogo'], 7)
        self.connection.cursor.assert_called_once_with()
        statements = [call.args[0] for call in self.cursor.execute.call_args_list]
        self.assertEqual(statements[0], 'SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        self.assertTrue(all(sql.startswith(('SET ', 'SELECT ')) for sql in statements))
        self.assertNotIn('REG_A', json.dumps(report))

    def test_marker_failure_and_backend_change_fail_without_local_fallback(self):
        self.cursor.fetchall.side_effect = [self.rows, []]
        status, report = self.run_audit()
        self.assertEqual(status, 1)
        self.assertNotIn('PRIVATE', json.dumps(report))
        self.cursor.fetchall.side_effect = [self.rows, self.markers]
        with patch.object(storage, 'enabled', side_effect=[True, False]):
            self.assertEqual(self.run_audit()[0], 1)


if __name__ == '__main__':
    unittest.main()
