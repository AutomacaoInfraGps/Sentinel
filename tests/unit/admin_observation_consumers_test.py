import ast
from datetime import datetime
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from flask import Flask, current_app, jsonify, request

from services import admin_observation_storage as storage
from services.admin_observation_repository import AdminObservationError, AdminObservationRepository
from services.fortinet_monitoring import classify_snapshot
from tests.unit.admin_observation_repository_test import Model

ROOT = Path(__file__).resolve().parents[2]


def sample():
    return {'atualizado_em': '2026-12-15T08:00:00', 'admin_eventos': [], 'dispositivos': {
        'FGT': {'nome': 'FGT', 'tipo': 'fortigate', 'admins': ['admin', 'old'],
                'novos': [], 'removidos': [], 'remocoes_pendentes': [],
                'consulta_valida': True, 'consulta_indisponivel': False,
                'ultima_coleta_valida': '2026-12-15T08:00:00'},
        '__fortianalyzer__': {'nome': 'FortiAnalyzer', 'tipo': 'fortianalyzer',
                             'admins': ['retained'], 'novos': [], 'removidos': []}}}


class AdminObservationConsumersTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='.test-admin-observation-', dir=ROOT)
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        (self.root / 'output').mkdir()
        self.source = self.root / 'output/dashboard_admins_cache.json'
        self.config, self.required = self.root / 'storage.json', self.root / 'required.json'
        for name, value in (('SOURCE_PATH', self.source), ('CONFIG_PATH', self.config), ('REQUIRED_PATH', self.required)):
            self.enterContext(patch.object(storage, name, value))
        self.enterContext(patch.dict('os.environ', {'COMPUTERNAME': 'RIGEL', 'SENTINEL_RUNTIME_MODE': 'production'}))
        self.db = Model()
        self.repo = AdminObservationRepository(connection_factory=self.db.connection)
        self.repo.initialize(sample())
        self.enterContext(patch.object(storage, 'AdminObservationRepository', return_value=self.repo))
        self.config.write_text('{"backend":"postgresql"}')
        self.required.write_text('{"version":1}')
        self.fmg = Mock()
        self.fmg.list_devices.return_value = {'result': [{'data': [{'name': 'FGT'}]}]}
        self.fmg.get_fortimanager_admins.return_value = ['central']
        self.fmg.get_fortigate_admins.return_value = ['admin']
        self.faz = Mock()
        self.faz.get_fortianalyzer_admins_status.return_value = {'visibilidade_completa': False}
        self.faz.get_admin_events.return_value = []
        self.app = Flask('admin-observation-tests')
        self.baseline = {'FGT': ['admin', 'old']}
        self.ns = {'datetime': datetime, 'json': json, 'PROJECT_ROOT': self.root,
                   'current_app': current_app, 'request': request, 'jsonify': jsonify,
                   'FortiManagerClient': Mock(return_value=self.fmg),
                   'FortiManagerClientError': RuntimeError, 'classify_snapshot': classify_snapshot,
                   'ENV_CONFIG': {}, '_get_fortimanager_adom': lambda: 'synthetic',
                   '_get_faz_client': lambda: self.faz, '_load_admin_baseline': lambda: self.baseline,
                   'render_template': lambda *args, **kwargs: kwargs,
                   'flash': Mock()}
        names = {'_carregar_cache_dashboard', '_salvar_cache_dashboard', '_invalidar_cache_dashboard',
                 '_mapa_ler_json_output', '_admin_leitura_sql', '_reconcile_faz_admin_snapshot',
                 'listar_admin_logins', 'admin_observation_unavailable'}
        nodes = [node for node in ast.parse((ROOT / 'web_config.py').read_text(encoding='utf-8-sig')).body
                 if isinstance(node, ast.FunctionDef) and node.name in names]
        self.assertEqual({node.name for node in nodes}, names)
        for node in nodes:
            node.decorator_list = []
        exec(compile(ast.Module(body=nodes, type_ignores=[]), 'web_config.py', 'exec'), self.ns)

    def collect(self):
        with self.app.test_request_context('/admin-logins?refresh=1'):
            return self.ns['listar_admin_logins'](return_data=True)

    def test_actual_collection_uses_prior_sql_and_confirms_pending_removal_twice(self):
        self.source.write_text('PRIVATE_INVALID_JSON')
        first = self.collect()
        self.assertEqual(first['dispositivos']['FGT']['remocoes_pendentes'], ['old'])
        self.assertEqual(first['dispositivos']['FGT']['removidos'], [])
        self.assertEqual(first['dispositivos']['__fortianalyzer__']['admins'], ['retained'])
        self.assertEqual(self.repo.read().revision, 2)
        second = self.collect()
        self.assertEqual(second['dispositivos']['FGT']['removidos'], ['old'])
        self.assertEqual(self.repo.read().revision, 3)
        self.assertEqual(self.source.read_text(), 'PRIVATE_INVALID_JSON')
        self.assertEqual(self.baseline, {'FGT': ['admin', 'old']})

    def test_failed_query_preserves_accounts_and_breaks_consecutive_removal_sequence(self):
        self.collect()
        self.fmg.get_fortigate_admins.side_effect = RuntimeError('synthetic unavailable')
        failed = self.collect()['dispositivos']['FGT']
        self.assertEqual(failed['admins'], ['admin'])
        self.assertEqual(failed['remocoes_pendentes'], [])
        self.assertFalse(failed['consulta_valida'])
        self.fmg.get_fortigate_admins.side_effect = None
        recovered = self.collect()['dispositivos']['FGT']
        self.assertEqual(recovered['remocoes_pendentes'], ['old'])
        self.assertEqual(recovered['removidos'], [])

    def test_revision_is_captured_before_device_calls_and_stale_collection_never_overwrites(self):
        def competing_collection(*args):
            current = self.repo.read()
            current.payload['total_disp'] = 99
            self.repo.save(current.payload, expected_revision=current.revision)
            return ['admin']
        self.fmg.get_fortigate_admins.side_effect = competing_collection
        with self.assertRaises(AdminObservationError) as error:
            self.collect()
        self.assertEqual(error.exception.code, 'conflito')
        self.assertEqual(self.repo.read().payload['total_disp'], 99)
        self.assertFalse(self.source.exists())

    def test_sql_read_or_commit_failure_is_explicit_without_json_fallback(self):
        self.source.write_text(json.dumps(sample()))
        self.db.row = None
        with self.assertRaises(AdminObservationError):
            self.collect()
        self.ns['FortiManagerClient'].assert_not_called()
        self.db.row = (1, 1, sample())
        self.db.fail_commit = True
        with self.assertRaises(AdminObservationError):
            self.collect()
        self.assertEqual(self.db.row, (1, 1, sample()))
        self.assertEqual(json.loads(self.source.read_text()), sample())

    def test_map_cache_and_page_reads_use_primary_and_do_not_reproject_old_shadow(self):
        self.source.write_text('invalid')
        with self.app.test_request_context('/admin-logins?area=ad'), \
                patch('services.admin_reader.project_payload', side_effect=AssertionError('No old projection')):
            self.assertEqual(self.ns['_mapa_ler_json_output']('dashboard_admins_cache.json'), sample())
            self.assertEqual(self.ns['_carregar_cache_dashboard']('admins'), sample())
            page = self.ns['listar_admin_logins']()
            self.assertEqual(page['dispositivos']['FGT']['admins'], ['admin', 'old'])
        self.ns['FortiManagerClient'].assert_not_called()

    def test_no_unversioned_sql_write_or_deletion_after_approval(self):
        self.source.write_text('original')
        self.ns['_invalidar_cache_dashboard']('admins')
        with self.assertRaises(AdminObservationError):
            self.ns['_salvar_cache_dashboard']('admins', sample())
        self.assertEqual(self.repo.read().revision, 1)
        self.assertEqual(self.source.read_text(), 'original')

    def test_legacy_collection_still_writes_json_and_does_not_change_sql(self):
        self.config.unlink()
        self.required.unlink()
        self.source.write_text(json.dumps(sample()))
        result = self.collect()
        self.assertEqual(json.loads(self.source.read_text(encoding='utf-8')), result)
        self.assertEqual(self.repo.read().revision, 1)

    def test_unavailable_error_http_contract_is_sanitized(self):
        for code, expected in (('indisponivel', 503), ('conflito', 409), ('dados_invalidos', 400)):
            with self.app.test_request_context():
                response, status = self.ns['admin_observation_unavailable'](AdminObservationError(code))
            self.assertEqual(status, expected)
            self.assertFalse(response.json['success'])

    def test_old_reader_and_shadow_refuse_before_reading_cache_or_connecting(self):
        from services import operational_admins as shadow, admin_reader as reader
        with patch.object(shadow, '_read', side_effect=AssertionError('No files')), \
                patch.object(shadow, 'connect_collector', side_effect=AssertionError('No SQL')):
            with self.assertRaises(shadow.SnapshotError):
                shadow.read_current_snapshot()
            self.assertFalse(shadow.poll_admin_catalog(Mock()))
            connection = Mock()
            with self.assertRaises(shadow.SnapshotError):
                shadow.write_admin_snapshot(connection, Mock())
            connection.cursor.assert_not_called()
        self.assertFalse(reader.enabled())
        with self.assertRaises(reader.AdminReadError):
            reader.fetch_snapshot()
        self.assertEqual(reader.project_payload(sample(), baseline={}, audit_surface='admin_logins'), (sample(), {}))


if __name__ == '__main__':
    unittest.main()
