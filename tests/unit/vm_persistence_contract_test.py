"""Static VM writer inventory and actual response boundaries without app imports."""

from copy import deepcopy
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from flask import Flask, jsonify
from scripts.database import audit_vm_persistence as audit
from tests.unit.vpn_manager_only_test import load_function


class VMPersistenceInventoryTest(unittest.TestCase):
    def analyze(self, source):
        return audit.analyze_source(source.encode(), 'web_config.py')

    def test_real_sources_include_all_seven_known_write_sites(self):
        report = audit.audit()
        self.assertEqual(report['arquivos_de_codigo_validos'], 4)
        self.assertEqual(report['pontos_de_gravacao_json'], 7)
        writers = {item['arquivo_codigo']: {entry['funcao'] for entry in item['gravacoes_arquivo']}
                   for item in report['arquivos']}
        self.assertEqual(writers['web_config.py'], {'carregar_vms_cadastradas', 'cadastrar_vm_no_sistema',
                         'remover_vm_do_sistema', 'atualizar_status_vm', 'verificar_vm'})
        self.assertEqual(writers['vm_manager.py'], {'verificar_vm_completo'})
        self.assertEqual(writers['gerenciar_vms.py'], {'GerenciadorVMsLocal._salvar_vms'})
        self.assertEqual(writers['executar_tudo.py'], set())

    def test_alias_join_keyword_modes_and_path_write(self):
        result = self.analyze('''
def save():
    path = os.path.join(ROOT, 'data', 'vms.json')
    alias = path
    with open(alias, mode='w') as stream:
        json.dump(payload, stream)
    (Path(ROOT) / 'data' / 'vms.json').write_text('PRIVATE')
    with open(alias, 'r+') as stream:
        pass
''')
        self.assertEqual(len(result['gravacoes_arquivo']), 3)
        self.assertNotIn('PRIVATE', json.dumps(result))

    def test_class_default_attribute_is_resolved_without_executing_constructor(self):
        result = self.analyze('''
class Manager:
    def __init__(self, file='PRIVATE_PATH/vms.json'):
        self.path = Path(file)
        raise RuntimeError('MUST NOT EXECUTE')
    def save(self):
        with self.path.open('w') as stream:
            pass
    def add(self):
        self.save()
''')
        self.assertEqual(result['gravacoes_arquivo'][0]['funcao'], 'Manager.save')
        self.assertIn('Manager.add', result['chamadores_transitivos_de_gravacao'])
        self.assertNotIn('PRIVATE_PATH', json.dumps(result))

    def test_nested_function_is_not_counted_as_parent_write(self):
        result = self.analyze('''
def outer():
    def inner():
        with open('data/vms.json', 'w') as stream:
            pass
''')
        self.assertEqual([entry['funcao'] for entry in result['gravacoes_arquivo']], ['outer.inner'])

    def test_read_only_file_ignored_other_filename_and_dynamic_mode_explicit(self):
        result = self.analyze('''
with open('data/vms.json') as source:
    pass
with open('data/other.json', 'w') as other:
    pass
with open('data/vms.json', mode=mode) as uncertain:
    pass
''')
        self.assertEqual(len(result['leituras_arquivo']), 1)
        self.assertEqual(len(result['aberturas_modo_indeterminado']), 1)
        self.assertEqual(result['gravacoes_arquivo'], [])

    def test_transitive_callers_include_loader_that_creates_missing_file(self):
        result = self.analyze('''
def load():
    with open('data/vms.json', 'w') as stream:
        pass
def helper():
    return load()
def api():
    return helper()
''')
        self.assertEqual(result['chamadores_transitivos_de_gravacao'], ['api', 'helper'])

    def test_cyclic_alias_does_not_recurse_forever(self):
        result = self.analyze('''
def save():
    a = b
    b = a
    with open(a, 'w') as stream:
        pass
''')
        self.assertEqual(result['gravacoes_arquivo'], [])

    def test_missing_or_invalid_source_is_explicit_and_never_imported(self):
        with tempfile.TemporaryDirectory() as root:
            (Path(root) / 'web_config.py').write_text("raise RuntimeError('PRIVATE')")
            (Path(root) / 'vm_manager.py').write_text('def bad(:')
            result = audit.audit(root)
        self.assertEqual(result['arquivos_de_codigo_validos'], 1)
        self.assertNotIn('PRIVATE', json.dumps(result))
        self.assertFalse(result['cadastro_json_lido'])
        self.assertTrue(result['caminhos_dinamicos_e_chamadas_indiretas_nao_totalmente_resolvidos'])

    def test_cli_returns_failure_for_incomplete_inventory(self):
        with patch.object(audit, 'audit', return_value={'arquivos_de_codigo_validos': 3}), \
                patch('sys.stdout', new_callable=io.StringIO):
            self.assertEqual(audit.main([]), 1)


class VMResponseBoundaryTest(unittest.TestCase):
    def setUp(self):
        self.sanitize = load_function('_sanitize_vm', {})
        self.vm = {'id': 'test', 'name': 'VM test', 'ip': '192.0.2.1', 'status': 'Unknown',
                   'last_check': None, 'username': 'account', 'password': 'PRIVATE_PASSWORD',
                   'credential_ref': 'PRIVATE_REF', 'details': {'memory': 4096, 'TOKEN': 'PRIVATE_TOKEN',
                   'items': [{'Password': 'PRIVATE_NESTED', 'name': 'disk'}]}}

    def test_nested_access_fields_removed_without_mutating_operational_input(self):
        before = deepcopy(self.vm)
        result = self.sanitize(self.vm)
        self.assertEqual(self.vm, before)
        self.assertNotIn('PRIVATE', json.dumps(result))
        self.assertEqual(result['status'], 'Unknown')
        self.assertIsNone(result['last_check'])
        self.assertEqual(result['details']['memory'], 4096)
        self.assertEqual(result['details']['items'], [{'name': 'disk'}])
        self.assertEqual(result['username'], 'account')

    def test_invalid_vm_no_longer_references_unrelated_fortimanager_variable(self):
        for invalid in (None, [], '', 1):
            self.assertEqual(self.sanitize(invalid), {})

    def response(self, function_name, *, success=True):
        app = Flask(__name__)
        raw = {'success': success, 'message': 'Original result', 'vm': deepcopy(self.vm)}
        register = MagicMock(return_value=raw)
        verify = MagicMock(return_value=raw)
        request = SimpleNamespace(get_json=lambda: {'nome': 'VM test', 'ip': '192.0.2.1',
                                  'usuario': 'account', 'senha': 'PRIVATE_PASSWORD', 'regional': 'REG_TEST'})
        ns = {'jsonify': jsonify, 'request': request, '_sanitize_vm': self.sanitize,
              'cadastrar_vm_no_sistema': register, 'verificar_vm_completo': verify}
        function = load_function(function_name, ns)
        with app.test_request_context():
            result = function('test') if function_name == 'api_verificar_vm' else function()
            body = result.get_json()
        self.assertEqual(body['success'], success)
        self.assertEqual(body['message'], 'Original result')
        self.assertNotIn('PRIVATE', json.dumps(body))
        self.assertEqual(raw['vm'], self.vm)
        return register, verify

    def test_actual_registration_response_has_no_password_or_token(self):
        register, verify = self.response('api_cadastrar_vm')
        register.assert_called_once()
        self.assertEqual(register.call_args.args[3], 'PRIVATE_PASSWORD')
        verify.assert_not_called()

    def test_actual_verification_response_has_no_password_or_token(self):
        register, verify = self.response('api_verificar_vm')
        verify.assert_called_once_with('test')
        register.assert_not_called()

    def test_failure_response_is_not_changed_to_success(self):
        self.response('api_cadastrar_vm', success=False)
        self.response('api_verificar_vm', success=False)

    def test_known_key_filter_does_not_claim_to_redact_free_text(self):
        self.assertEqual(self.sanitize({'description': 'unreviewed text'}), {'description': 'unreviewed text'})


if __name__ == '__main__':
    unittest.main()
