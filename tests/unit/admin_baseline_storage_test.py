import ast
from copy import deepcopy
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from flask import Flask, request

from services import admin_baseline_storage as storage
from services.admin_baseline_repository import AdminBaselineRepository, AdminBaselineError
from tests.unit.admin_baseline_repository_test import Model, sample
from tests.unit.vpn_manager_only_test import load_function


class AdminBaselineStorageTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / 'baseline.json'
        self.config, self.required = self.root / 'storage.json', self.root / 'required.json'
        self.environment = self.root / 'environment.json'
        self.environment.write_text(json.dumps({'fortianalyzer': {'admin_baseline_file': 'baseline.json'}}))
        for name, value in (('ROOT', self.root), ('CONFIG_PATH', self.config), ('REQUIRED_PATH', self.required)):
            self.enterContext(patch.object(storage, name, value))
        self.enterContext(patch.dict('os.environ', {'COMPUTERNAME': 'RIGEL', 'SENTINEL_RUNTIME_MODE': 'production'}))
        self.db = Model()
        self.repo = AdminBaselineRepository(connection_factory=self.db.connection)
        self.repo.initialize(sample())
        self.factory = self.enterContext(patch.object(storage, 'AdminBaselineRepository', return_value=self.repo))
        self.namespace = {'_get_admin_baseline_path': lambda: str(self.source)}
        self.load = load_function('_load_admin_baseline', self.namespace)
        self.save = load_function('_save_admin_baseline', self.namespace)
        self.namespace.update(request=request, flash=Mock(),
                              _invalidar_cache_dashboard=Mock(),
                              redirect=lambda value: value, url_for=lambda endpoint, **kwargs: endpoint)
        self.app = Flask(__name__)

    def configure(self):
        self.config.write_text('{"backend":"postgresql"}')
        self.required.write_text('{"version":1}')

    def route(self, name):
        return load_function(name, self.namespace)

    def test_absent_flags_keep_legacy_json_contract_without_sql(self):
        self.assertEqual(self.load(), {})
        self.save(sample())
        self.assertEqual(self.load(), sample())
        self.factory.assert_not_called()

    def test_active_sql_load_and_save_never_create_or_read_legacy_json(self):
        self.configure()
        self.assertFalse(self.source.exists())
        document = self.load()
        document['DEVICE_PRIVATE'].append('new')
        self.save(document)
        self.assertEqual(self.repo.read().revision, 2)
        self.assertEqual(self.load()['DEVICE_PRIVATE'][-1], 'new')
        self.assertFalse(self.source.exists())
        self.assertNotIn('PRIVATE', repr(document))

    def test_invalid_missing_duplicate_or_nonproduction_flags_never_fall_back(self):
        self.source.write_text(json.dumps(sample()))
        for name, content in (('CONFIG_PATH', '{}'), ('CONFIG_PATH', 'invalid'),
                              ('CONFIG_PATH', '{"backend":"other","backend":"postgresql"}'),
                              ('REQUIRED_PATH', '{"version":true}'),
                              ('REQUIRED_PATH', '{"version":2,"version":1}')):
            self.configure()
            getattr(storage, name).write_text(content)
            with self.subTest(name=name), self.assertRaises(AdminBaselineError):
                self.load()
        self.configure()
        self.config.unlink()
        with self.assertRaises(AdminBaselineError):
            self.load()
        self.configure()
        self.required.unlink()
        with self.assertRaises(AdminBaselineError):
            self.load()
        self.configure()
        for host, mode in (('DEV', 'production'), ('RIGEL', 'hml')):
            with patch.dict('os.environ', {'COMPUTERNAME': host, 'SENTINEL_RUNTIME_MODE': mode}), \
                    self.assertRaises(AdminBaselineError):
                self.load()
        self.factory.assert_not_called()

    def test_unavailable_or_uninitialized_sql_is_not_an_empty_or_local_baseline(self):
        self.configure()
        self.source.write_text(json.dumps(sample()))
        original = self.source.read_bytes()
        for error in (AdminBaselineError(), AdminBaselineError('nao_inicializado')):
            with patch.object(self.repo, 'read', side_effect=error), self.assertRaises(AdminBaselineError):
                self.load()
        self.assertEqual(self.source.read_bytes(), original)

    def test_sql_ignores_corrupt_json_and_does_not_rewrite_it_after_approval(self):
        self.source.write_text('PRIVATE_INVALID_LOCAL_JSON')
        original = self.source.read_bytes()
        self.configure()
        approve = self.route('admin_aprovar_usuario')
        with self.app.test_request_context(method='POST'):
            approve('DEVICE_PRIVATE', 'new')
        self.assertIn('new', self.load()['DEVICE_PRIVATE'])
        self.assertEqual(self.source.read_bytes(), original)

    def test_invalid_account_is_not_saved_or_reported_as_approved(self):
        self.configure()
        approve = self.route('admin_aprovar_usuario')
        with self.app.test_request_context(method='POST'), self.assertRaises(AdminBaselineError):
            approve('DEVICE_PRIVATE', ' invalid')
        self.assertEqual(self.repo.read().revision, 1)
        self.namespace['flash'].assert_not_called()
        self.namespace['_invalidar_cache_dashboard'].assert_not_called()

    def test_revision_is_isolated_between_callers_and_cannot_be_reused(self):
        self.configure()
        first, second = self.load(), self.load()
        first['DEVICE_PRIVATE'].append('new')
        self.save(first)
        second['__fortimanager__'].remove('Admin')
        for document in (second, first):
            with self.assertRaises(AdminBaselineError):
                self.save(document)
        self.assertEqual(self.load()['__fortimanager__'], ['Admin', 'admin'])

    def test_backend_change_cannot_write_sql_document_to_json_or_plain_dict_to_sql(self):
        self.configure()
        document = self.load()
        self.required.unlink()
        self.config.unlink()
        with self.assertRaises(AdminBaselineError):
            self.save(document)
        self.assertFalse(self.source.exists())
        self.configure()
        with self.assertRaises(AdminBaselineError):
            self.save(sample())

    def test_configured_source_change_or_alternative_path_blocks_stale_write(self):
        self.configure()
        document = self.load()
        self.environment.write_text(json.dumps({'fortianalyzer': {'admin_baseline_file': 'other.json'}}))
        with self.assertRaises(AdminBaselineError):
            self.save(document)
        with self.assertRaises(AdminBaselineError):
            self.load()
        self.assertEqual(self.repo.read().revision, 1)

    def test_approval_removal_and_definition_preserve_route_semantics(self):
        self.configure()
        approve = self.route('admin_aprovar_usuario')
        remove = self.route('admin_remover_baseline')
        define = self.route('admin_definir_baseline')
        with self.app.test_request_context(method='POST'):
            approve('DEVICE_PRIVATE', 'new')
            approve('DEVICE_PRIVATE', 'new')
            remove('DEVICE_PRIVATE', 'new')
        with self.app.test_request_context(method='POST', data={'device_key': 'DEVICE_PRIVATE',
                                                               'admins': 'z, a,z, ,a'}):
            define()
        result = self.load()
        self.assertEqual(result['DEVICE_PRIVATE'], ['a', 'z'])
        self.assertEqual(result['__fortimanager__'], ['Admin', 'admin'])
        self.assertEqual(result['device_private'], ['Admin'])
        self.assertFalse(self.source.exists())

    def test_failed_commit_does_not_invalidate_cache_or_flash_success(self):
        self.configure()
        before = deepcopy(self.db.row)
        save = self.repo.save
        def fail(*args, **kwargs):
            self.db.fail_commit = True
            try:
                return save(*args, **kwargs)
            finally:
                self.db.fail_commit = False
        approve = self.route('admin_aprovar_usuario')
        with self.app.test_request_context(method='POST'), \
                patch.object(self.repo, 'save', side_effect=fail), self.assertRaises(AdminBaselineError):
            approve('DEVICE_PRIVATE', 'new')
        self.namespace['flash'].assert_not_called()
        self.namespace['_invalidar_cache_dashboard'].assert_not_called()
        self.assertEqual(self.db.row, before)

    def test_concurrent_approval_causes_conflict_without_retry_or_success(self):
        self.configure()
        save = self.repo.save
        def concurrent(payload, *, expected_revision):
            other = sample()
            other['DEVICE_PRIVATE'].append('other')
            save(other, expected_revision=expected_revision)
            return save(payload, expected_revision=expected_revision)
        approve = self.route('admin_aprovar_usuario')
        with self.app.test_request_context(method='POST'), \
                patch.object(self.repo, 'save', side_effect=concurrent), self.assertRaises(AdminBaselineError):
            approve('DEVICE_PRIVATE', 'new')
        self.assertIn('other', self.load()['DEVICE_PRIVATE'])
        self.assertNotIn('new', self.load()['DEVICE_PRIVATE'])
        self.namespace['flash'].assert_not_called()

    def test_operator_gate_blocks_approval_before_loading_sql_or_baseline(self):
        approve = self.route('admin_aprovar_usuario')
        gate = load_function('enforce_operation_permissions', {
            'request': request, 'current_user': SimpleNamespace(is_authenticated=True),
            '_current_user_groups': lambda: set(), 'can_operate_sentinel': lambda groups: False,
            '_OPERATOR_ONLY_ENDPOINTS': {'admin_aprovar_usuario'},
            '_forbidden_response': lambda: ('denied', 403)})
        self.app.before_request(gate)
        self.app.add_url_rule('/approve', endpoint='admin_aprovar_usuario', methods=['POST'],
                              view_func=lambda: approve('DEVICE_PRIVATE', 'new'))
        self.configure()
        response = self.app.test_client().post('/approve')
        self.assertEqual(response.status_code, 403)
        self.factory.assert_not_called()

    def test_real_operator_allowlist_and_login_decorators_are_unchanged(self):
        tree = ast.parse((Path(__file__).resolve().parents[2] / 'web_config.py').read_text(encoding='utf-8'))
        assignment = next(node for node in tree.body if isinstance(node, ast.Assign)
                          and any(isinstance(target, ast.Name) and target.id == '_OPERATOR_ONLY_ENDPOINTS'
                                  for target in node.targets))
        endpoints = {'admin_aprovar_usuario', 'admin_remover_baseline', 'admin_definir_baseline'}
        self.assertTrue(endpoints <= ast.literal_eval(assignment.value))
        for node in tree.body:
            if isinstance(node, ast.FunctionDef) and node.name in endpoints:
                self.assertTrue(any(isinstance(item, ast.Name) and item.id == 'login_required'
                                    for item in node.decorator_list))

    def test_http_error_contract_does_not_export_accounts_or_raw_driver_errors(self):
        handler = load_function('admin_baseline_unavailable', {'jsonify': lambda payload: payload})
        for code, expected in (('conflito', 409), ('dados_invalidos', 400), ('indisponivel', 503)):
            payload, status = handler(AdminBaselineError(code))
            self.assertEqual(status, expected)
            self.assertFalse(payload['success'])
            self.assertNotIn('PRIVATE', str(payload))


if __name__ == '__main__':
    unittest.main()
