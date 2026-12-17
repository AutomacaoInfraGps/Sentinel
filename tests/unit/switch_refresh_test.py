"""Real batch collector, normalized SQL writer and job functions; no live API."""
from contextlib import redirect_stdout
from copy import deepcopy
import io
import json
from pathlib import Path
import shutil
import subprocess
from threading import RLock
import unittest
from unittest.mock import Mock, patch

from flask import jsonify
from gerenciar_switches import GerenciadorSwitches
from services.switch_refresh import ZabbixSwitchRefresh
from services import switch_observation_repository as repository, switch_observation_storage as storage
from tests.unit import switch_observation_consumers_test as consumer_tests
from tests.unit.switch_observation_atomic_projection_test import ProjectionModel
from tests.unit.vpn_manager_only_test import load_function

PROJECT = repository._project_normalized
ROOT = Path(__file__).resolve().parents[2]


class SwitchRefreshTest(unittest.TestCase):
    def setUp(self):
        self.fixture = consumer_tests.SwitchObservationConsumersTest()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.manager = ZabbixSwitchRefresh.__new__(ZabbixSwitchRefresh)
        self.manager.__dict__.update({key: value for key, value in self.fixture.manager.__dict__.items()
                                     if key != '_call_api'})
        self.manager._switches_load_lock = RLock()
        self.manager.verificar_switch = Mock(side_effect=AssertionError('No per-device verification'))
        self.manager.verificar_todos_switches = Mock(side_effect=AssertionError('No per-device writes'))
        self.db = ProjectionModel()
        self.repo = repository.SwitchObservationRepository(connection_factory=self.db.connection,
                                                           projection_writer=PROJECT)
        original = self.fixture.repo.read().payload
        self.repo.initialize(original)
        self.enterContext(patch.object(storage, 'SwitchObservationRepository', return_value=self.repo))
        self.api = self.enterContext(patch.object(GerenciadorSwitches, '_call_api', side_effect=self.reply))
        self.namespace = {'app': self.fixture.app,
            '_novo_manager_atualizacao_switches': lambda: self.manager,
            '_update_background_job': Mock(), '_publicar_switches_atualizados': Mock(),
            '_complete_background_job': Mock(), '_fail_background_job': Mock()}
        for name in ('_atualizar_switches_zabbix', '_build_switches_resumo', '_execute_switches_job', '_run_switches_job'):
            load_function(name, self.namespace)

    def reply(self, method, params):
        if method == 'hostgroup.get':
            return {'result': [{'groupid': '1', 'name': 'REG_TEST'}]}
        if method == 'host.get':
            return {'result': [{'hostid': str(number), 'name': 'SWITCH_' + str(number),
                'host': 'SWITCH_' + str(number), 'status': '0',
                'interfaces': [{'ip': '192.0.2.' + str(number)}]}
                for number in range(1, 174)]}
        return {'result': []}

    def test_all_and_reload_alias_each_publish_173_switches_once_and_use_real_projection(self):
        for mode in ('all', 'reload'):
            before = self.repo.read().revision
            self.db.sql.clear()
            with redirect_stdout(io.StringIO()):
                self.namespace['_run_switches_job']('synthetic', mode=mode)
            self.assertEqual(self.repo.read().revision, before + 1)
            self.assertEqual(len(self.repo.read().payload), 173)
            self.assertEqual(len(self.db.normalized), 173)
            self.assertEqual(sum(sql == repository.UPDATE_SQL for sql in self.db.sql), 1)
            self.namespace['_fail_background_job'].assert_not_called()
            result = self.namespace['_complete_background_job'].call_args.kwargs['result']
            self.assertEqual(result['total'], 173)
            self.assertTrue(result['inventario_atualizado'])
            self.manager.verificar_switch.assert_not_called()
            self.manager.verificar_todos_switches.assert_not_called()
        self.assertFalse(self.fixture.source.exists())

    def test_api_error_in_optional_problem_query_cannot_publish_healthy_empty_alerts(self):
        # Exercise the legacy helper that catches exceptions; the batch writer
        # must still reject publication after that helper swallowed an API failure.
        del self.manager._carregar_problemas_ativos_por_host
        self.api.side_effect = lambda method, params: ({'error': {'message': 'PRIVATE'}}
            if method == 'problem.get' else self.reply(method, params))
        before = deepcopy((self.db.row, self.db.normalized))
        with redirect_stdout(io.StringIO()), patch.object(self.fixture.app.logger, 'exception'):
            self.namespace['_run_switches_job']('synthetic', mode='all')
        self.assertEqual((self.db.row, self.db.normalized), before)
        self.namespace['_complete_background_job'].assert_not_called()
        self.namespace['_publicar_switches_atualizados'].assert_not_called()
        self.namespace['_fail_background_job'].assert_called_once()

    def test_sql_failure_or_empty_api_fails_job_without_false_success_or_json(self):
        for failure in ('commit', 'empty'):
            before = deepcopy((self.db.row, self.db.normalized))
            self.db.fail_commit = failure == 'commit'
            if failure == 'empty':
                self.api.side_effect = lambda *args: {'result': []}
            self.namespace['_fail_background_job'].reset_mock()
            with redirect_stdout(io.StringIO()), patch.object(self.fixture.app.logger, 'exception'):
                self.namespace['_run_switches_job']('synthetic', mode='all')
            self.assertEqual((self.db.row, self.db.normalized), before)
            self.namespace['_complete_background_job'].assert_not_called()
            self.namespace['_fail_background_job'].assert_called_once()
        self.assertFalse(self.fixture.source.exists())

    def test_template_exposes_one_zabbix_update_and_separate_readonly_firmware_query(self):
        source = (ROOT / 'templates/switches.html').read_text(encoding='utf-8')
        self.assertIn('Atualizar switches', source)
        self.assertNotIn('onclick="recarregarSwitchesZabbix', source)
        self.assertNotIn('function recarregarSwitchesZabbix', source)
        self.assertEqual(source.count('id="btn-verificar-todos"'), 1)
        self.assertIn('id="btn-verificar-firmwares"', source)
        self.assertIn('window.location.reload();', source)

    def test_sql_failure_log_exposes_only_operation_type_and_valid_sqlstate(self):
        class DriverError(RuntimeError):
            sqlstate = '57014'
        def broken(**kwargs):
            raise DriverError('PRIVATE_SQL_AND_VALUES')
        self.repo._connection_factory = broken
        with self.assertLogs(repository.__name__, level='WARNING') as captured:
            with self.assertRaises(repository.SwitchObservationError):
                self.repo.read()
        self.assertIn('sqlstate=57014', repr(captured.output))
        self.assertNotIn('PRIVATE', repr(captured.output))

    @unittest.skipUnless(shutil.which('node'), 'Node required for UI callback execution')
    def test_actual_update_javascript_posts_one_job_and_reloads_after_success(self):
        source = (ROOT / 'templates/switches.html').read_text(encoding='utf-8')
        function = source.split('function verificarTodosSwitches(', 1)[1].split('function verificarFirmwaresSwitches(', 1)[0]
        script = """
const calls = []; let switchesSyncMode;
const noop = () => {};
const showLoading=noop, hideLoading=noop, showLoadingOverlay=noop, hideLoadingOverlay=noop;
const showToast=noop, setSwitchesSyncProgress=noop, lerNumero=()=>1;
const aplicarResultadosSwitches = result => calls.push(['results', result]);
const setTimeout = fn => fn();
const window = {location: {reload: () => calls.push(['reload'])}};
const $ = () => ({text: noop});
$.ajax = options => {
  calls.push(['post', options.url]);
  const pending = {done: fn => {fn({success:true,job_id:'one'}); return pending}, fail:()=>pending};
  return pending;
};
const acompanharJobSwitches = (id, callbacks) => callbacks.onComplete({total:173,resultados:{SW:{status:'online'}}});
""" + 'function verificarTodosSwitches(' + function + "\nverificarTodosSwitches({}); console.log(JSON.stringify(calls));"
        result = subprocess.run([shutil.which('node')], input=script, text=True, capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = json.loads(result.stdout)
        self.assertEqual([call for call in calls if call[0] == 'post'], [['post', '/api/switches/verificar']])
        self.assertEqual(calls[-1], ['reload'])


if __name__ == '__main__':
    unittest.main()
