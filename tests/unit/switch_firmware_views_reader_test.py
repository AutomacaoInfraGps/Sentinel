"""Existing switch pages keep job permissions, matching and mutation behavior unchanged."""

import ast
from copy import deepcopy
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from services import switch_firmware_reader as reader
from tests.unit import switch_firmware_reader_test as fixtures
from tests.unit.operational_switch_firmware_sources_audit_test import firmware, cache_record
from tests.unit.operational_switch_firmware_capture_test import capture
from scripts.database.import_switch_firmware_catalog import build_catalog
from scripts.database.sync_switch_firmware_catalog import _marker
import json
from tests.unit.vpn_manager_only_test import load_function


class SwitchFirmwareViewsReaderTest(unittest.TestCase):
    setUp = fixtures.SwitchFirmwareReaderTest.setUp
    prepare = fixtures.SwitchFirmwareReaderTest.prepare
    load = fixtures.SwitchFirmwareReaderTest.load

    def namespace(self, allowed=True):
        scheduler = MagicMock()
        scheduler.list_firmware_inventory.return_value = [firmware(checked_at_brasilia='LOCAL_FORMAT')]
        scheduler.get_latest_failed_schedule_for_host.return_value = {'id': 7, 'status': 'failed'}
        switch = {'host': 'NAME_PRIVATE', 'ip': '192.0.2.1', 'regional': 'REG_PRIVATE', 'modelo': 'manual-model'}
        namespace = {'switch_update_scheduler': scheduler,
                     '_usuario_pode_atualizar_switch': lambda user: allowed,
                     'current_user': SimpleNamespace(get_id=lambda: 'test'),
                     '_resolver_switch_update': lambda host: deepcopy(switch),
                     'gerenciador_switches': MagicMock(),
                     '_normalizar_host_switch': lambda value: str(value or '').strip().lower(),
                     '_preferred_switch_model': lambda current, detected, source: current,
                     'render_template': lambda template, **kwargs: kwargs,
                     'flash': MagicMock(), 'redirect': lambda url: url, 'url_for': lambda name, **kwargs: name}
        load_function('_switch_firmware_inventory_leitura_sql', namespace)
        return namespace

    def test_preflight_get_keeps_model_policy_dates_and_failed_job_without_triggering_actions(self):
        self.load()
        namespace = self.namespace()
        function = load_function('atualizar_switch', namespace)
        with patch.object(reader, 'fetch_snapshot') as fetch:
            result = function('NAME_PRIVATE')
        self.assertEqual(result['switch']['modelo'], 'manual-model')
        self.assertEqual(result['switch']['firmware_version'], firmware()['current_version'])
        self.assertEqual(result['switch']['firmware_checked_at'], 'LOCAL_FORMAT')
        self.assertEqual(result['last_failed_job'], {'id': 7, 'status': 'failed'})
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['preflight_switch']['fontes']['postgresql'], 1)
        fetch.assert_not_called()
        self.assertEqual([call[0] for call in namespace['switch_update_scheduler'].method_calls],
                         ['list_firmware_inventory', 'get_latest_failed_schedule_for_host'])

    def test_preflight_permission_check_runs_before_inventory_and_sql(self):
        self.load()
        namespace = self.namespace(allowed=False)
        function = load_function('atualizar_switch', namespace)
        with patch.object(reader, 'project_records') as project:
            self.assertEqual(function('NAME_PRIVATE'), 'listar_switches')
        project.assert_not_called()
        namespace['switch_update_scheduler'].list_firmware_inventory.assert_not_called()

    def test_edit_post_does_not_read_sql_inventory_or_change_existing_core_lock_logic(self):
        namespace = self.namespace()
        namespace['request'] = SimpleNamespace(method='POST', form={'modelo': 'LOCAL', 'local': 'ROOM', 'is_core': '0'})
        manager = namespace['gerenciador_switches']
        manager.obter_switch.return_value = {'host': 'NAME_PRIVATE', 'is_core': False}
        function = load_function('editar_switch', namespace)
        with patch.object(reader, 'project_records') as project:
            self.assertEqual(function('NAME_PRIVATE'), 'listar_switches')
        project.assert_not_called()
        namespace['switch_update_scheduler'].list_firmware_inventory.assert_not_called()
        manager.atualizar_metadados.assert_called_once_with('NAME_PRIVATE', modelo='LOCAL', local='ROOM', is_core=False)

    def test_native_unresolved_inventory_is_not_dropped_bound_or_renamed(self):
        cache = {'NAME_PRIVATE': cache_record(), 'OTHER_PRIVATE': cache_record(hostid='2'),
                 'CONFLICT': cache_record(hostid='3', ip='192.0.2.4'),
                 'IP_TARGET': cache_record(hostid='4', ip='192.0.2.3')}
        records = [firmware(), firmware(host='192.0.2.3', ip_address='192.0.2.3', switch_name='CONFLICT'),
                   firmware(host='192.0.2.9', ip_address='192.0.2.9', switch_name='MISSING')]
        payload = capture(records, json.dumps(cache).encode())
        catalog = build_catalog(json.dumps(payload).encode())
        prepared = reader.prepare_snapshot(catalog.source, _marker(catalog), [(*row, True) for row in catalog.rows], self.now)
        reader.CONFIG_PATH.write_text('{"enabled":true}')
        with patch.object(reader, 'fetch_snapshot', return_value=prepared):
            self.assertTrue(reader.refresh())
        helper = load_function('_switch_firmware_inventory_leitura_sql', {})
        for surface in reader.READ_SURFACES:
            result = helper(records, audit_surface=surface)
            self.assertEqual(result, records)
            self.assertTrue(all('hostid' not in item and 'vinculo_confirmado' not in item for item in result))
            self.assertEqual(reader.read_audit_snapshot()['por_superficie'][surface]['fontes']['postgresql'], 3)

    def test_optional_failure_preserves_local_inventory_and_existing_route_hooks(self):
        helper = load_function('_switch_firmware_inventory_leitura_sql', {})
        records = [firmware()]
        with patch.object(reader, 'project_records', side_effect=RuntimeError('PRIVATE')):
            self.assertIs(helper(records, audit_surface='switches'), records)
        tree = ast.parse((reader.ROOT / 'web_config.py').read_text(encoding='utf-8'))
        calls_by_function = {}
        for function in (node for node in tree.body if isinstance(node, ast.FunctionDef)):
            calls_by_function[function.name] = [node for node in ast.walk(function)
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                and node.func.id == '_switch_firmware_inventory_leitura_sql']
        self.assertEqual({name for name, calls in calls_by_function.items() if calls},
                         {'listar_switches', 'editar_switch', 'atualizar_switch'})
        self.assertTrue(all(len(calls_by_function[name]) == 1 for name in ('listar_switches', 'editar_switch', 'atualizar_switch')))
        startup = ast.parse((reader.ROOT / 'run_web_service.py').read_text(encoding='utf-8'))
        imports = [node for node in ast.walk(startup) if isinstance(node, ast.ImportFrom)
                   and node.module == 'services.switch_firmware_reader']
        self.assertEqual(len(imports), 1)
        self.assertTrue(any(isinstance(node, ast.Try) and imports[0] in node.body for node in ast.walk(startup)))


if __name__ == '__main__':
    unittest.main()
