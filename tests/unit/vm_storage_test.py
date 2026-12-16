"""Exercise disabled-by-default VM adapters without importing the app or collectors."""

import ast
from copy import deepcopy
from datetime import datetime
import io
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from flask import Flask, jsonify
from services import vm_storage as storage
from services import vm_catalog_reader as reader
from services.vm_repository import VMRepository, VMRepositoryError, VMCredentials
from tests.unit import vm_repository_test as fixtures
from tests.unit.vpn_manager_only_test import load_function

ROOT = Path(__file__).resolve().parents[2]


def isolated(name, filename, namespace):
    tree = ast.parse((ROOT / filename).read_text(encoding='utf-8-sig'))
    node = next(item for item in tree.body if getattr(item, 'name', None) == name)
    node.decorator_list = []
    exec(compile(ast.Module(body=[node], type_ignores=[]), filename, 'exec'), namespace)
    return namespace[name]


class VMStorageTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.config = root / 'storage.json'
        self.required = root / 'required.json'
        self.enterContext(patch.object(storage, 'CONFIG_PATH', self.config))
        self.enterContext(patch.object(storage, 'REQUIRED_PATH', self.required))
        self.enterContext(patch.dict(os.environ, COMPUTERNAME='RIGEL', SENTINEL_RUNTIME_MODE='production'))
        self.db = fixtures.Database()
        self.protector = fixtures.MemoryProtector()
        self.factory = MagicMock(return_value=self.db)
        self.repo = VMRepository(connection_factory=self.factory, protector=self.protector, require_activation=True)

    def activate(self):
        self.config.write_text('{"backend":"postgresql"}')
        self.required.write_text('{"version":1}')
        self.db.activation = (1,)
        self.enterContext(patch.object(storage, 'repository', return_value=self.repo))

    def seed(self):
        self.activate()
        return self.repo.create(fixtures.catalog(), fixtures.CODE, credentials=VMCredentials('PRIVATE_USER', ' PRIVATE_PASSWORD '))

    def namespace(self):
        ns = {'datetime': datetime, 'jsonify': jsonify}
        for name in ('_sanitize_vm', '_vm_storage_failure', 'carregar_vms_cadastradas',
                     '_vms_cadastro_leitura_sql', '_get_vm_credentials', 'cadastrar_vm_no_sistema',
                     'remover_vm_do_sistema', 'atualizar_status_vm'):
            load_function(name, ns)
        return ns

    def manager(self):
        klass = isolated('GerenciadorVMsLocal', 'gerenciar_vms.py', {'Path': Path, 'datetime': datetime})
        return klass('NEVER_READ/vms.json')

    def test_no_settings_means_legacy_without_connecting(self):
        with patch.object(storage, 'VMRepository') as factory:
            self.assertFalse(storage.enabled())
        factory.assert_not_called()

    def test_sql_requires_both_guard_and_authorized_runtime(self):
        self.config.write_text('{"backend":"postgresql"}')
        with self.assertRaises(VMRepositoryError):
            storage.enabled()
        self.required.write_text('{"version":1}')
        self.assertTrue(storage.enabled())
        for key, value in (('COMPUTERNAME', 'DEV'), ('SENTINEL_RUNTIME_MODE', 'homologation')):
            with patch.dict(os.environ, {key: value}), self.assertRaises(VMRepositoryError):
                storage.enabled()

    def test_guard_prevents_legacy_or_missing_or_invalid_config(self):
        self.required.write_text('{"version":1}')
        for value in (None, '{"backend":"legacy"}', '{"enabled":true}', 'null', '{'):
            with self.subTest(value=value):
                if value is not None:
                    self.config.write_text(value)
                with self.assertRaises(VMRepositoryError):
                    storage.enabled()

    def test_invalid_guard_never_returns_to_json(self):
        self.config.write_text('{"backend":"postgresql"}')
        for guard in ('{"version":2}', '{"version":true}', 'null', '{"version":1,"extra":0}'):
            with self.subTest(guard=guard):
                self.required.write_text(guard)
                with self.assertRaises(VMRepositoryError):
                    storage.enabled()

    def test_unreadable_config_fails_closed(self):
        with patch.object(Path, 'read_text', side_effect=PermissionError('PRIVATE')):
            with self.assertRaises(VMRepositoryError) as caught:
                storage.enabled()
        self.assertNotIn('PRIVATE', str(caught.exception))

    def test_runtime_repository_always_requires_sql_activation(self):
        self.config.write_text('{"backend":"postgresql"}')
        self.required.write_text('{"version":1}')
        with patch.object(storage, 'VMRepository') as factory:
            storage.repository()
        factory.assert_called_once_with(require_activation=True)

    def test_empty_sql_schema_is_not_an_authorized_empty_inventory(self):
        with self.assertRaises(VMRepositoryError):
            self.repo.list()
        self.assertFalse(any(sql.startswith(fixtures.module.READ_SQL) for sql, _ in self.db.queries))

    def test_target_and_access_use_single_readonly_connection(self):
        self.seed()
        self.factory.reset_mock()
        self.db.queries.clear()
        record, access = self.repo.target('vm-original', expected_ip='192.0.2.1')
        self.assertEqual(record.catalog['ip'], '192.0.2.1')
        self.assertEqual(access.password, ' PRIVATE_PASSWORD ')
        self.factory.assert_called_once_with(read_only=True)
        self.assertNotIn('PRIVATE', repr(self.db.queries))

    def test_stale_target_rejected_before_decryption(self):
        self.seed()
        with patch.object(self.repo, '_codec', side_effect=AssertionError('Forbidden')):
            with self.assertRaises(VMRepositoryError) as caught:
                self.repo.target('vm-original', expected_ip='192.0.2.2')
        self.assertEqual(caught.exception.code, 'conflito')

    def test_web_list_never_opens_legacy_file_or_decrypts(self):
        self.seed()
        load = self.namespace()['carregar_vms_cadastradas']
        with patch('builtins.open', side_effect=AssertionError('File forbidden')), \
                patch.object(self.repo, '_codec', side_effect=AssertionError('Decrypt forbidden')):
            result = load()
        self.assertEqual(result, [fixtures.catalog()])

    def test_web_database_failure_is_not_an_empty_success(self):
        self.seed()
        ns = self.namespace()
        self.factory.side_effect = OSError('PRIVATE DB credentials')
        with patch('builtins.open', side_effect=AssertionError('File forbidden')):
            with self.assertRaises(VMRepositoryError):
                ns['carregar_vms_cadastradas']()

    def test_web_create_never_saves_plaintext_or_uses_second_resolution_id(self):
        self.activate()
        function = self.namespace()['cadastrar_vm_no_sistema']
        with patch('builtins.open', side_effect=AssertionError('File forbidden')):
            result = function('VM test', '192.0.2.1', 'PRIVATE_USER', ' PRIVATE_PASSWORD ', 'Rio de Janeiro')
        self.assertTrue(result['success'])
        self.assertNotIn('PRIVATE', json.dumps(result))
        self.assertEqual(len(result['vm']['id']), 39)
        self.assertEqual(self.repo.credentials(result['vm']['id']).password, ' PRIVATE_PASSWORD ')

    def test_failed_commit_is_not_reported_as_success_or_replayed(self):
        self.activate()
        self.db.commit_failure = True
        function = self.namespace()['cadastrar_vm_no_sistema']
        with patch('builtins.open', side_effect=AssertionError('File forbidden')):
            with self.assertRaises(VMRepositoryError):
                function('VM test', '192.0.2.1', 'PRIVATE_USER', 'pw', 'Rio de Janeiro')
        self.assertEqual(self.db.rows, {})
        self.factory.assert_called_once()

    def test_web_delete_and_operator_declaration_use_repository(self):
        self.seed()
        ns = self.namespace()
        with patch('builtins.open', side_effect=AssertionError('File forbidden')):
            self.assertTrue(ns['atualizar_status_vm']('vm-original', 'Unknown')['success'])
            self.assertEqual(self.repo.get('vm-original').declaration_origin, 'operador')
            self.assertTrue(ns['remover_vm_do_sistema']('vm-original')['success'])
        self.assertEqual(self.db.rows, {})
        self.assertEqual(self.db.access, {})

    def test_web_credential_lookup_never_uses_environment_secret(self):
        self.seed()
        ns = self.namespace()
        ns['ENV_CONFIG'] = {'server_manager': {'username': 'WRONG', 'password': 'WRONG'}}
        self.assertEqual(ns['_get_vm_credentials'](fixtures.catalog()), ('PRIVATE_USER', ' PRIVATE_PASSWORD '))

    def test_old_projection_cannot_overwrite_primary_or_read_retired_file(self):
        self.seed()
        helper = self.namespace()['_vms_cadastro_leitura_sql']
        with patch.object(reader, 'project_records', side_effect=AssertionError('Old projection forbidden')):
            self.assertEqual(helper([fixtures.catalog()], audit_surface='vms'), [fixtures.catalog()])
        with patch.object(Path, 'read_bytes', side_effect=AssertionError('Source forbidden')):
            self.assertFalse(reader.enabled())
            with self.assertRaises(reader.VMReadError):
                reader.fetch_snapshot()

    def test_all_vm_http_read_and_write_routes_expose_failure_not_success(self):
        self.seed()
        app = Flask(__name__)
        ns = self.namespace()
        failure = VMRepositoryError()
        fail = MagicMock(side_effect=failure)
        ns.update(carregar_vms_cadastradas=fail, cadastrar_vm_no_sistema=fail,
                  remover_vm_do_sistema=fail, verificar_vm_completo=fail)
        routes = {'listar_vms': (), 'vm_relatorio': ('vm-original',), 'api_listar_vms': (),
                  'api_listar_vms_regional': ('Rio de Janeiro',), 'api_detalhes_vm': ('vm-original',),
                  'api_servicos_vm': ('vm-original',), 'api_logs_vm': ('vm-original',),
                  'api_relatorio_vm': ('vm-original',), 'api_conectar_vm': ('vm-original',),
                  'api_verificar_vm': ('vm-original',), 'api_relatorio_vms': (),
                  'api_cadastrar_vm': (), 'api_remover_vm': ('vm-original',)}
        from flask import request
        ns['request'] = request
        with app.test_request_context(json={'nome': 'test', 'ip': '192.0.2.1', 'usuario': 'u',
                                           'senha': 'PRIVATE', 'regional': fixtures.CODE}):
            for name, args in routes.items():
                with self.subTest(route=name):
                    response, status = load_function(name, ns)(*args)
                    self.assertEqual(status, 503)
                    self.assertFalse(response.get_json()['success'])
                    self.assertNotIn('PRIVATE', response.get_data(as_text=True))

    def test_conflicts_have_409_and_no_raw_driver_message(self):
        app = Flask(__name__)
        with app.app_context():
            response, status = storage.http_error(VMRepositoryError('conflito'))
        self.assertEqual(status, 409)
        self.assertFalse(response.get_json()['success'])

    def test_verifier_persists_only_after_captured_ip_still_matches(self):
        self.seed()
        online = MagicMock(return_value=True)
        details = MagicMock(return_value={'success': True, 'details': {'operatingSystem': 'test', 'processors': 2}})
        result = storage.verify('vm-original', online, details)
        self.assertTrue(result['success'])
        self.assertNotIn('PRIVATE', json.dumps(result))
        self.assertEqual(self.repo.get('vm-original').declaration_origin, 'vm_manager_declarado')
        details.assert_called_once_with('192.0.2.1', 'PRIVATE_USER', ' PRIVATE_PASSWORD ')

    def test_verifier_rejects_late_result_after_ip_change(self):
        self.seed()
        def change(ip):
            self.repo.update_catalog('vm-original', {'ip': '192.0.2.2'}, expected_revision=1)
            return False
        with self.assertRaises(VMRepositoryError) as caught:
            storage.verify('vm-original', change, MagicMock())
        self.assertEqual(caught.exception.code, 'conflito')
        self.assertEqual(self.db.declarations, {})

    def test_verifier_does_not_resurrect_deleted_vm(self):
        self.seed()
        def remove(ip):
            self.repo.delete('vm-original', expected_revision=1)
            return False
        with self.assertRaises(VMRepositoryError):
            storage.verify('vm-original', remove, MagicMock())
        self.assertEqual(self.db.rows, {})

    def test_remote_exception_never_leaks_credentials_or_saves_fake_result(self):
        self.seed()
        with self.assertRaises(VMRepositoryError) as caught:
            storage.verify('vm-original', MagicMock(side_effect=RuntimeError('PRIVATE_PASSWORD')), MagicMock())
        self.assertNotIn('PRIVATE', str(caught.exception))
        self.assertEqual(self.db.declarations, {})

    def test_actual_vm_manager_sql_branch_has_no_json_access(self):
        self.seed()
        function = isolated('verificar_vm_completo', 'vm_manager.py',
                            {'verificar_vm_online': lambda ip: False, 'obter_detalhes_vm': MagicMock()})
        with patch('builtins.open', side_effect=AssertionError('File forbidden')):
            self.assertTrue(function('vm-original')['success'])

    def test_local_web_verifier_no_longer_generates_simulated_hardware_in_sql_mode(self):
        self.seed()
        real = MagicMock(return_value={'success': True})
        function = load_function('verificar_vm', {'verificar_vm_completo': real})
        self.assertTrue(function('vm-original')['success'])
        real.assert_called_once_with('vm-original')

    def test_cli_lists_without_secrets_and_refuses_full_list_save(self):
        self.seed()
        with patch('builtins.open', side_effect=AssertionError('File forbidden')):
            manager = self.manager()
            self.assertEqual(manager.vms, [fixtures.catalog()])
            with self.assertRaises(VMRepositoryError):
                manager._salvar_vms()

    def test_cli_stale_revision_does_not_overwrite_new_catalog(self):
        self.seed()
        manager = self.manager()
        self.repo.update_catalog('vm-original', {'name': 'Updated'}, expected_revision=1)
        with self.assertRaises(VMRepositoryError) as caught:
            manager.atualizar_regional_vm('vm-original', fixtures.CODE)
        self.assertEqual(caught.exception.code, 'conflito')
        self.assertEqual(self.repo.get('vm-original').catalog['name'], 'Updated')

    def test_cli_does_not_infer_regional_or_pick_first_duplicate_name(self):
        self.seed()
        self.repo.create(fixtures.catalog(id='vm-second', ip='192.0.2.2'), fixtures.CODE)
        manager = self.manager()
        with self.assertRaises(VMRepositoryError):
            manager.remover_vm('VM test')
        with self.assertRaises(VMRepositoryError):
            manager.atualizar_regional_vm('vm-original', 'OTHER')
        self.assertEqual(len(self.db.rows), 2)

    def test_cli_add_does_not_rewrite_previously_loaded_inventory(self):
        self.seed()
        manager = self.manager()
        with patch('sys.stdout', new_callable=io.StringIO), \
                patch('builtins.open', side_effect=AssertionError('File forbidden')):
            self.assertTrue(manager.adicionar_vm('Second', '192.0.2.2', 'u', ' p ', fixtures.CODE))
        self.assertEqual(len(self.db.rows), 2)
        self.assertEqual(manager.vms, [])

    def test_collector_loading_branch_never_stats_or_reads_retired_file(self):
        self.seed()
        tree = ast.parse((ROOT / 'executar_tudo.py').read_text(encoding='utf-8-sig'))
        block = next(node for node in tree.body if isinstance(node, ast.Try) and any(
            isinstance(item, ast.Assign) and any(isinstance(t, ast.Name) and t.id == 'vms_sql_only'
                                                for t in item.targets) for item in node.body))
        ns = {'PROJECT_ROOT': ROOT}
        # Execute only the real import/select/load prelude, never the collector loop.
        statements = block.body[:4]
        with patch.object(Path, 'exists', side_effect=AssertionError('Stat forbidden')), \
                patch('builtins.open', side_effect=AssertionError('File forbidden')), \
                patch.object(storage, 'enabled', return_value=True):
            exec(compile(ast.Module(body=statements, type_ignores=[]), 'executar_tudo.py', 'exec'), ns)
        self.assertEqual(ns['vms_configuradas'], [fixtures.catalog()])

    def test_rdp_sql_mode_does_not_decrypt_or_populate_windows_credential_cache(self):
        self.seed()
        import re
        app = Flask(__name__)
        ns = self.namespace()
        run = MagicMock()
        ns.update(os=SimpleNamespace(name='nt'), re=re, ENV_CONFIG={},
                  request=SimpleNamespace(host='127.0.0.1:5000', remote_addr='127.0.0.1'),
                  subprocess=SimpleNamespace(run=run, Popen=MagicMock()))
        with app.app_context(), patch.object(self.repo, '_codec', side_effect=AssertionError('Decrypt forbidden')):
            response = load_function('api_conectar_vm', ns)('vm-original')
        self.assertTrue(response.get_json()['success'])
        run.assert_not_called()
        ns['subprocess'].Popen.assert_called_once_with(['mstsc', '/v:192.0.2.1'])

    def test_powershell_receives_exact_access_over_stdin_not_script_or_argv(self):
        import vm_manager
        private_password = ' PRIVATE_\"\' $();` Unicode_\u00e9 '
        observed = []
        def execute(args, **kwargs):
            raw = kwargs['input']
            self.assertEqual(json.loads(raw)['password'], private_password)
            self.assertEqual(json.loads(raw)['username'], 'PRIVATE_USER')
            self.assertNotIn('PRIVATE', repr(args))
            if '-File' in args:
                code = Path(args[args.index('-File') + 1]).read_text()
                self.assertNotIn('PRIVATE', code)
                self.assertIn('[Console]::In.ReadToEnd()', code)
            observed.append(args)
            return SimpleNamespace(stdout='{}', stderr='', returncode=0)
        for name in ('obter_servicos_vm', 'obter_logs_vm', 'obter_detalhes_vm',
                     'gerar_relatorio_completo', 'gerar_relatorio_simples'):
            with self.subTest(helper=name), tempfile.TemporaryDirectory() as root:
                original = tempfile.NamedTemporaryFile
                def temporary(*args, **kwargs):
                    return original(*args, dir=root, **kwargs)
                with patch.object(vm_manager, 'verificar_vm_online', return_value=True), \
                        patch.object(vm_manager.tempfile, 'NamedTemporaryFile', side_effect=temporary), \
                        patch.object(vm_manager.subprocess, 'run', side_effect=execute), \
                        patch('sys.stdout', new_callable=io.StringIO):
                    getattr(vm_manager, name)('192.0.2.1', 'PRIVATE_USER', private_password)
        self.assertEqual(len(observed), 5)
        self.assertIn('-NonInteractive', observed[-1])


if __name__ == '__main__':
    unittest.main()
