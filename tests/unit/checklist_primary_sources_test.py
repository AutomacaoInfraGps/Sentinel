import ast
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from dashboard_security_sections import _load, build_security_dashboard
from services import admin_observation_storage as admins
from services import firewall_observation_storage as firewalls
from services import checklist_switches as switches
from services.switch_observation_repository import SwitchObservationError

ROOT = Path(__file__).resolve().parents[2]


class ChecklistSecuritySourcesTest(unittest.TestCase):
    def test_each_selected_sql_source_never_reads_legacy_json(self):
        for name, storage in [('firewalls', firewalls), ('admins', admins)]:
            payload = {'synthetic': name}
            with self.subTest(name=name), patch.object(storage, 'enabled', return_value=True), \
                    patch.object(storage, 'read', return_value=SimpleNamespace(payload=payload)) as read, \
                    patch.object(Path, 'read_text', side_effect=AssertionError('No legacy reads')):
                self.assertEqual(_load(ROOT, name), payload)
            read.assert_called_once_with(ROOT/'output'/f'dashboard_{name}_cache.json')

    def test_sql_and_invalid_selection_failures_do_not_become_empty_reports(self):
        for name, storage, error in [('firewalls', firewalls, firewalls.FirewallObservationError),
                                     ('admins', admins, admins.AdminObservationError)]:
            with self.subTest(name=name), patch.object(storage, 'enabled', return_value=True), \
                    patch.object(storage, 'read', side_effect=error()), \
                    patch.object(Path, 'read_text', side_effect=AssertionError('No legacy reads')):
                with self.assertRaises(error):
                    _load(ROOT, name)
            with patch.object(storage, 'enabled', side_effect=error()), \
                    patch.object(Path, 'read_text', side_effect=AssertionError('No legacy reads')):
                with self.assertRaises(error):
                    _load(ROOT, name)

    def test_sql_data_populates_actual_cards_without_json_files(self):
        fw = {'atualizado_em':'2026-12-22T10:00:00', 'firewalls_por_regional':{
            'REG_TESTE':[{'nome':'FW-SYNTHETIC','status_disponibilidade':'online',
                          'licencas':[{'nome':'FortiCare','status':'valid','dias_restantes':100}]}]}}
        admin = {'atualizado_em':'2026-12-22T10:00:00', 'dispositivos':{
            'CENTRAL':{'nome':'CENTRAL-SYNTHETIC','tipo':'fortimanager','consulta_valida':True,
                       'admins':['synthetic-account'],'novos':[],'removidos':[]}}}
        original = deepcopy((fw, admin))
        with patch('services.regional_structure_storage.enabled', return_value=True), \
                patch('dashboard_security_sections._load_regional_info', return_value={'REG_TESTE':{'nome':'Teste'}}), \
                patch.object(firewalls, 'enabled', return_value=True), \
                patch.object(firewalls, 'read', return_value=SimpleNamespace(payload=fw)), \
                patch.object(admins, 'enabled', return_value=True), \
                patch.object(admins, 'read', return_value=SimpleNamespace(payload=admin)), \
                patch.object(Path, 'read_text', side_effect=AssertionError('No legacy reads')):
            result = build_security_dashboard(ROOT)
        self.assertEqual(result['firewall_availability_counts']['online'], 1)
        self.assertEqual(result['firewall_counts']['ok'], 1)
        self.assertEqual(result['admin_counts']['ok'], 1)
        self.assertIn('FW-SYNTHETIC', result['firewall_detail'])
        self.assertIn('CENTRAL-SYNTHETIC', result['admin_detail'])
        self.assertEqual((fw, admin), original)


class ChecklistSwitchSourcesTest(unittest.TestCase):
    def test_primary_collects_one_bulk_inventory_and_reloads_published_sql(self):
        manager = Mock()
        manager.switches = [{'host':'SYNTHETIC-A','hostid':'1','status':'online'},
                            {'host':'SYNTHETIC-B','hostid':'2','status':'maintenance'}]
        manager._carregar_switches_api.return_value = True
        with patch.object(switches.storage, 'enabled', return_value=True):
            result = switches.collect_results(manager)
        self.assertEqual(result['SYNTHETIC-A']['status'], 'online')
        self.assertEqual(result['SYNTHETIC-B']['status'], 'maintenance')
        self.assertEqual(manager.mock_calls, [unittest.mock.call._carregar_switches_api(),
                                               unittest.mock.call._carregar_switches_sql()])
        result['SYNTHETIC-A']['status'] = 'offline'
        self.assertEqual(manager.switches[0]['status'], 'online')

    def test_legacy_collection_is_unchanged(self):
        manager = Mock()
        manager.verificar_todos_switches.return_value = {'SYNTHETIC':{'status':'online'}}
        with patch.object(switches.storage, 'enabled', return_value=False):
            self.assertEqual(switches.collect_results(manager), manager.verificar_todos_switches.return_value)
        manager._carregar_switches_api.assert_not_called()

    def test_failed_or_empty_or_ambiguous_publication_does_not_return_zero_counts(self):
        for records in ([], [{'host':'same'},{'host':'same'}], [{'host':None}]):
            manager = Mock(switches=records)
            manager._carregar_switches_api.return_value = True
            with patch.object(switches.storage, 'enabled', return_value=True):
                with self.assertRaises(SwitchObservationError):
                    switches.collect_results(manager)
            manager.verificar_todos_switches.assert_not_called()
        manager = Mock()
        manager._carregar_switches_api.return_value = False
        with patch.object(switches.storage, 'enabled', return_value=True):
            with self.assertRaises(SwitchObservationError):
                switches.collect_results(manager)
        manager._carregar_switches_sql.assert_not_called()

    def test_actual_checklist_does_not_swallow_primary_switch_errors(self):
        tree = ast.parse((ROOT/'executar_tudo.py').read_text(encoding='utf-8'))
        block = next(node for node in tree.body if isinstance(node, ast.Try) and
                     any(isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and
                         n.func.id == 'collect_switch_results' for n in ast.walk(node)))
        handler = next(h for h in block.handlers if isinstance(h.type, ast.Tuple) and
                       any(isinstance(n, ast.Name) and n.id == 'SwitchObservationError' for n in ast.walk(h.type)))
        self.assertIsInstance(handler.body[0], ast.Raise)


if __name__ == '__main__':
    unittest.main()
