import ast
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import io
from contextlib import redirect_stdout
import json
from unittest.mock import Mock, patch
import unittest

from flask import request, redirect, jsonify
from gerenciar_switches import GerenciadorSwitches
from services import switch_reader as reader, switch_observation_storage as storage
from services.switch_observation_repository import SwitchObservationError
from scripts.database import audit_switch_reader as audit, audit_readers
from tests.unit import switch_observation_consumers_test as fixtures


class SwitchPrimaryAuditTest(unittest.TestCase):
    def setUp(self):
        fixtures.SwitchObservationConsumersTest.setUp(self)
        self.now = datetime.now(timezone.utc)
        self.db.stored_at = self.now - timedelta(seconds=1)
        self.enterContext(patch.object(reader, 'STATUS_PATH', self.root / 'status.json'))
        self.enterContext(patch.object(reader, '_now', return_value=self.now))
        self.enterContext(patch.object(reader, '_snapshot', {}))
        self.enterContext(patch.object(reader, '_loaded_at', None))

    def test_worker_and_default_audits_use_only_sanitized_primary_telemetry(self):
        with patch.object(reader, 'fetch_snapshot', side_effect=AssertionError('No old mirror')):
            self.assertTrue(reader.refresh())
        status = json.loads(reader.STATUS_PATH.read_text())
        self.assertEqual(status['registros_confirmados'], 1)
        self.assertNotIn('PRIVATE', json.dumps(status))
        with patch.object(storage, 'read', side_effect=AssertionError('No SQL in default audit')):
            report = audit.inspect_primary()
            self.assertTrue(report['prontidao_confirmada'])
            self.assertFalse(report['postgresql_acesso_tentado'])
            self.assertTrue(audit_readers.inspect_reader('switches', 'switch_reader', self.now)['prontidao_confirmada'])

    def test_failed_sql_or_invalid_flags_clear_counts_and_never_confirm_empty(self):
        reader.refresh()
        self.db.row = None
        self.assertFalse(reader.refresh())
        report = audit.inspect_primary(check_database=True)
        self.assertFalse(report['estado_sql_confirmado'])
        self.assertIsNone(report['registros_confirmados'])
        self.required.write_text('invalid')
        self.assertFalse(reader.refresh())
        self.assertEqual(json.loads(reader.STATUS_PATH.read_text())['modo'], 'indisponivel')

    def test_explicit_sql_check_requires_no_json_or_status_file(self):
        self.assertFalse(self.source.exists())
        report = audit.inspect_primary(check_database=True)
        self.assertTrue(report['estado_sql_confirmado'])
        self.assertEqual(report['registros_confirmados'], 1)
        self.assertFalse(report['cadastro_json_lido'])

    def test_old_future_or_invalid_status_cannot_prove_readiness(self):
        reader.refresh()
        baseline = json.loads(reader.STATUS_PATH.read_text())
        for delta in (-11, 1):
            status = deepcopy(baseline)
            status['consultado_em_utc'] = (self.now + timedelta(seconds=delta)).isoformat()
            self.assertFalse(audit_readers.summarize_switch_primary_status(status, now=self.now, max_age=10)['prontidao_confirmada'])
        for field, value in (('registros_confirmados', True), ('revisao', 0)):
            status = deepcopy(baseline)
            status[field] = value
            with self.assertRaises(ValueError):
                audit_readers.summarize_switch_primary_status(status, now=self.now, max_age=10)

    def route(self, name, namespace):
        node = next(node for node in ast.parse((fixtures.ROOT / 'web_config.py').read_text(encoding='utf-8-sig')).body
                    if isinstance(node, ast.FunctionDef) and node.name == name)
        node.decorator_list = []
        exec(compile(ast.Module(body=[node], type_ignores=[]), 'web_config.py', 'exec'), namespace)
        return namespace[name]

    def namespace(self, allowed=True):
        return {'request': request, 'redirect': redirect, 'jsonify': jsonify,
                'flash': Mock(), 'url_for': lambda name: '/' + name,
                '_display_regional_catalog': lambda: {'REG_TEST': {'nome': 'Test'}},
                '_filter_regional_dict_for_current_user': lambda items: items if allowed else {},
                '_normalizar_host_switch': lambda name: name.strip().casefold()}

    def test_actual_local_create_and_delete_routes_use_sql_without_excel_or_equipment(self):
        ns = self.namespace()
        create = self.route('cadastrar_switch', ns)
        with self.app.test_request_context('/switches/cadastrar', method='POST',
                data={'host': 'LOCAL', 'ip': '192.0.2.20', 'regional': 'REG_TEST', 'modelo': 'Declared'}):
            response = create()
        self.assertEqual(response.status_code, 302)
        local = self.repo.read().payload['LOCAL']
        self.assertTrue(local['local_only'])
        self.assertIsNone(local['ultima_verificacao'])
        self.assertEqual(local['status'], 'desconhecido')
        delete = self.route('api_excluir_switch', ns)
        with self.app.test_request_context('/api/switches/excluir/LOCAL', method='DELETE'):
            response = delete('LOCAL')
        self.assertTrue(response.get_json()['success'])
        self.assertNotIn('LOCAL', self.repo.read().payload)
        self.assertIn('PRIVATE_HOST', self.repo.read().payload)
        self.assertFalse(self.source.exists())
        self.manager._call_api.assert_not_called()

    def test_native_delete_and_out_of_scope_create_or_delete_never_mutate(self):
        delete = self.route('api_excluir_switch', self.namespace())
        with self.app.test_request_context('/delete', method='DELETE'):
            response, status = delete('PRIVATE_HOST')
        self.assertEqual(status, 409)
        for name in ('cadastrar_switch', 'api_excluir_switch'):
            route = self.route(name, self.namespace(allowed=False))
            with self.app.test_request_context('/operation', method='POST' if name == 'cadastrar_switch' else 'DELETE',
                    data={'host': 'LOCAL', 'ip': '192.0.2.20', 'regional': 'REG_TEST'}):
                response, status = route() if name == 'cadastrar_switch' else route('PRIVATE_HOST')
            self.assertEqual(status, 403)
        self.assertEqual(self.repo.read().revision, 1)

    def test_local_duplicate_and_invalid_region_or_ip_do_not_create_false_measurement(self):
        create = self.route('cadastrar_switch', self.namespace())
        for address, region in (('invalid', 'REG_TEST'), ('192.0.2.20', 'NOVA')):
            with self.app.test_request_context('/create', method='POST',
                    data={'host': 'LOCAL', 'ip': address, 'regional': region}):
                self.assertEqual(create().status_code, 302)
        self.repo.create_local('LOCAL', {'local_only': True, 'regional': 'REG_TEST'}, expected_revision=1)
        with self.assertRaises(SwitchObservationError):
            self.repo.create_local('local', {'local_only': True, 'regional': 'REG_TEST'}, expected_revision=2)
        with self.assertRaises(SwitchObservationError):
            self.repo.remove_local('PRIVATE_HOST', expected_revision=2)
        self.assertEqual(self.repo.read().revision, 2)

    def test_primary_startup_never_contacts_zabbix_and_sql_failure_does_not_select_excel(self):
        for error in (None, SwitchObservationError()):
            with patch('gerenciar_switches.load_environment_file', return_value={}), \
                    patch('gerenciar_switches.is_hml', return_value=False, create=True), \
                    patch.object(GerenciadorSwitches, '_carregar_config'), \
                    patch.object(GerenciadorSwitches, '_carregar_switches_sql', side_effect=error) as sql, \
                    patch.object(GerenciadorSwitches, '_carregar_switches_api') as api, \
                    patch.object(GerenciadorSwitches, '_carregar_switches') as excel, redirect_stdout(io.StringIO()):
                GerenciadorSwitches()
            sql.assert_called_once()
            api.assert_not_called()
            excel.assert_not_called()

    def test_reload_job_really_collects_after_sql_only_startup_and_failures_never_complete(self):
        from flask import current_app
        ns = {'app': self.app, 'GerenciadorSwitches': Mock(return_value=self.manager),
              '_novo_manager_atualizacao_switches': Mock(return_value=self.manager),
              '_update_background_job': Mock(), '_publicar_switches_atualizados': Mock(),
              '_complete_background_job': Mock(), '_fail_background_job': Mock(), 'current_app': current_app}
        self.route('_atualizar_switches_zabbix', ns)
        self.route('_build_switches_resumo', ns)
        execute = self.route('_execute_switches_job', ns)
        self.manager._carregar_switches_api = Mock(wraps=self.manager._carregar_switches_api_unlocked)
        with self.app.app_context(), redirect_stdout(io.StringIO()):
            execute('synthetic', mode='reload')
        self.manager._carregar_switches_api.assert_called_once()
        ns['_complete_background_job'].assert_called_once()
        self.assertEqual(self.repo.read().revision, 2)
        ns['_complete_background_job'].reset_mock()
        self.manager._call_api.side_effect = RuntimeError('PRIVATE')
        with self.app.app_context(), patch.object(self.app.logger, 'exception'), redirect_stdout(io.StringIO()):
            execute('synthetic', mode='reload')
        ns['_complete_background_job'].assert_not_called()
        ns['_fail_background_job'].assert_called_once()
        self.assertEqual(self.repo.read().revision, 2)

    def test_getters_and_firmware_snapshot_ignore_stale_memory_and_preserve_ipv6(self):
        self.manager.switches = [{'host': 'PRIVATE_HOST', 'hostid': '12345', 'ip': '192.0.2.99'}]
        payload = self.repo.read().payload
        payload['PRIVATE_HOST']['ip'] = '2001:db8::1'
        self.repo.publish(payload, expected_revision=1, full_inventory=True)
        self.assertEqual(self.manager.obter_switch('PRIVATE_HOST')['ip'], '2001:db8::1')
        self.manager._converter_ip_numerico = Mock(side_effect=AssertionError('Do not convert IPv6'))
        self.assertEqual(self.manager.obter_switches_regional('REG_TEST')[0]['ip'], '2001:db8::1')
        snapshot = self.route('_switches_firmware_snapshot', {'_mapa_ler_json_output': lambda name: {},
                                                            'gerenciador_switches': self.manager})
        self.assertEqual(snapshot(), [])

    def test_exact_host_wins_but_ambiguous_alias_never_selects_a_firmware_target(self):
        initial = self.repo.read().payload
        second = deepcopy(initial['PRIVATE_HOST'])
        second['hostid'] = '999'
        initial['private_host'] = second
        self.repo.publish(initial, expected_revision=1, full_inventory=True)
        self.assertEqual(self.manager.obter_switch('PRIVATE_HOST')['hostid'], '12345')
        with self.assertRaises(SwitchObservationError):
            self.manager.obter_switch('Private_Host')

    def test_duplicate_api_display_names_cannot_silently_drop_an_identity(self):
        hosts = [{'hostid': identifier, 'name': 'DUPLICATE_SWITCH'} for identifier in ('12345', '999')]
        self.manager._call_api.side_effect = lambda method, params: (
            {'result': [{'groupid': '1'}]} if method == 'hostgroup.get' else {'result': hosts})
        with redirect_stdout(io.StringIO()), self.assertRaises(SwitchObservationError):
            self.manager._carregar_switches_api_unlocked()
        self.assertEqual(self.repo.read().revision, 1)
