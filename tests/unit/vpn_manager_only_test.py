"""Exercise actual route functions through AST isolation, without app or equipment imports."""
import ast
from pathlib import Path
import unittest
from unittest.mock import MagicMock


ROOT = Path(__file__).resolve().parents[2]


def load_function(name, namespace):
    from services.vpn_observation_repository import VPNObservationError
    from services.server_observation_repository import ServerObservationError
    from services.unifi_observation_repository import UniFiObservationError
    from services.switch_firmware_inventory_repository import FirmwareInventoryError
    namespace.setdefault('VPNObservationError', VPNObservationError)
    namespace.setdefault('ServerObservationError', ServerObservationError)
    namespace.setdefault('UniFiObservationError', UniFiObservationError)
    namespace.setdefault('FirmwareInventoryError', FirmwareInventoryError)
    module = ast.parse((ROOT / 'web_config.py').read_text(encoding='utf-8-sig'))
    function = next(node for node in module.body if isinstance(node, ast.FunctionDef) and node.name == name)
    function.decorator_list = []
    # The isolated route tests replace only the maintenance I/O boundary.
    if ('_maintenance_for_display' not in namespace and 'gerenciador_switches' in namespace
            and any(isinstance(node, ast.Name) and node.id == '_maintenance_for_display'
                    for node in ast.walk(function))):
        def maintenance(kind):
            manager = namespace['gerenciador_switches']
            if kind == 'hosts':
                return manager.obter_hosts_em_manutencao_direta(cache_seconds=0)
            return manager.obter_manutencoes_ativas(cache_seconds=60)
        namespace['_maintenance_for_display'] = maintenance
    exec(compile(ast.Module(body=[function], type_ignores=[]), 'web_config.py', 'exec'), namespace)
    return namespace[name]


class ManagerOnlyVpnTests(unittest.TestCase):
    def test_success_uses_manager_once_no_ssh_or_direct_api(self):
        manager = MagicMock()
        manager.obter_vpn_ipsec.side_effect = AssertionError('Direct SSH forbidden')
        manager.autenticar.side_effect = AssertionError('Direct API forbidden')
        manager.obter_vpn_ipsec_fortimanager.return_value = {
            'success': True, 'source': 'fortimanager_proxy',
            'vpns': [{'tunel': 'T001_TEST_01', 'status': 'down', 'vpn_source': 'fortimanager_proxy'}]}
        collect = load_function('_obter_vpns_operacionais', {'gerenciador_fortigate': manager})
        result = collect()
        manager.obter_vpn_ipsec_fortimanager.assert_called_once_with()
        manager.obter_vpn_ipsec.assert_not_called()
        manager.autenticar.assert_not_called()
        self.assertEqual(result['source'], 'fortimanager_proxy')
        self.assertEqual(result['vpns'][0]['status'], 'down')
        self.assertNotIn('warning', result)

    def test_failure_or_invalid_response_never_tries_direct_access(self):
        for response in ({'success': False, 'message': 'Sem acesso', 'source': 'fortimanager'}, None, []):
            manager = MagicMock()
            manager.obter_vpn_ipsec_fortimanager.return_value = response
            collect = load_function('_obter_vpns_operacionais', {'gerenciador_fortigate': manager})
            result = collect()
            self.assertFalse(result['success'])
            self.assertEqual(result['source'], 'fortimanager')
            manager.obter_vpn_ipsec.assert_not_called()

    def test_publication_preserves_source_and_removes_fallback_label(self):
        prepared = [{'tunel': 'T001_TEST_01', 'regional': 'REG_TEST', 'vpn_source': 'fortimanager_proxy'}]
        regionals = MagicMock()
        publish = MagicMock()
        collect = load_function('_collect_and_publish_vpns', {
            'load_operational_state': lambda: {},
            '_obter_vpns_operacionais': lambda: {'success': True, 'source': 'fortimanager_proxy', 'vpns': prepared},
            'gerenciador_regionais': regionals,
            '_prepare_vpn_operational_records': lambda rows: rows,
            'publish_group_records': publish})
        result = collect()
        self.assertIn('Fonte: FortiManager.', result['message'])
        self.assertNotIn('fallback', result['message'])
        self.assertEqual(result['vpns'][0]['vpn_source'], 'fortimanager_proxy')
        publish.assert_called_once_with('vpns', prepared, source='vpn_manual')

    def test_app_and_checklist_entrypoints_no_longer_call_direct_collector(self):
        for file in ('web_config.py', 'executar_tudo.py'):
            module = ast.parse((ROOT / file).read_text(encoding='utf-8-sig'))
            calls = [node.func.attr for node in ast.walk(module) if isinstance(node, ast.Call)
                     and isinstance(node.func, ast.Attribute)]
            self.assertNotIn('obter_vpn_ipsec', calls)
            self.assertIn('obter_vpn_ipsec_fortimanager', calls)
        web = (ROOT / 'web_config.py').read_text(encoding='utf-8-sig')
        self.assertIn('else _obter_vpns_operacionais()', web)
        self.assertIn('result = _obter_vpns_operacionais()', web)

    def test_sql_source_guard_remains_unchanged(self):
        # Manager identity has not been homologated as the existing SSH/serial SQL identity.
        sql_importer = (ROOT / 'scripts/database/import_vpn_catalog.py').read_text(encoding='utf-8')
        self.assertIn("record.get('vpn_source') != 'fortigate_ssh'", sql_importer)


if __name__ == '__main__':
    unittest.main()
