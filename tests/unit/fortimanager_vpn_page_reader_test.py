"""Exercise actual VPN view functions without importing Flask app, AD or equipment."""

import ast
from copy import deepcopy
from datetime import datetime
import io
import json
from pathlib import Path
import types
import unittest
from unittest.mock import MagicMock, patch

from services import fortimanager_vpn_reader as reader
from scripts.database import audit_fortimanager_vpn_reader as audit
from tests.unit import fortimanager_vpn_reader_test as reader_tests
from tests.unit.vpn_manager_only_test import load_function


ROOT = Path(__file__).resolve().parents[2]


class VPNBatchReaderTest(unittest.TestCase):
    setUp = reader_tests.FortiManagerVPNReaderTest.setUp
    enable = reader_tests.FortiManagerVPNReaderTest.enable
    load = reader_tests.FortiManagerVPNReaderTest.load

    def test_batch_checks_config_once_and_never_opens_sql(self):
        self.load()
        records = [deepcopy(self.record) for _ in range(169)]
        with patch.object(reader, 'enabled', return_value=True) as enabled, \
                patch.object(reader, 'fetch_snapshot') as fetch:
            projected = reader.project_records(records)
        self.assertEqual(projected, records)
        enabled.assert_called_once_with()
        fetch.assert_not_called()
        self.assertEqual(reader.read_audit_snapshot()['fontes'], {'postgresql': 169, 'cache_local': 0})

    def test_disabled_batch_does_not_read_config_or_change_data(self):
        records = [dict(self.record, interface='N/A', extra='local')]
        with patch.object(reader, 'enabled') as enabled, patch.object(reader, 'fetch_snapshot') as fetch:
            projected = reader.project_records(records)
        self.assertEqual(projected, records)
        projected[0]['extra'] = 'changed-copy'
        self.assertEqual(records[0]['extra'], 'local')
        enabled.assert_not_called()
        fetch.assert_not_called()

    def test_empty_batch_does_not_read_or_start_anything(self):
        with patch.object(reader, 'enabled') as enabled, patch.object(reader, 'fetch_snapshot') as fetch:
            self.assertEqual(reader.project_records([]), [])
        enabled.assert_not_called()
        fetch.assert_not_called()

    def test_legacy_interface_representation_and_absent_fields_are_preserved(self):
        self.load()
        original = dict(self.record, interface='N/A')
        self.assertEqual(reader.project_records([original]), [original])
        original.pop('interface')
        self.assertEqual(reader.project_records([original]), [original])

    def test_mixed_ssh_newer_local_and_sql_use_exact_identity(self):
        self.load()
        records = [dict(self.record), dict(self.record, vpn_source='fortigate_ssh'),
                   dict(self.record, coletado_em=self.now.isoformat(), status='offline')]
        self.assertEqual(reader.project_records(records), records)
        counts = reader.read_audit_snapshot()['fontes']
        self.assertEqual(counts, {'postgresql': 1, 'cache_local': 2})

    def test_published_telemetry_has_no_identity_and_is_read_by_audit_process(self):
        self.load()
        reader.project_records([self.record])
        reader._publish_status('leitura_preparada', 2)
        with patch.object(audit, 'datetime', wraps=datetime) as clock, \
                patch('sys.stdout', new_callable=io.StringIO) as output:
            clock.now.return_value = self.now
            self.assertEqual(audit.main([]), 0)
        result = json.loads(output.getvalue())
        self.assertTrue(result['telemetria_disponivel'])
        self.assertTrue(result['leitor_preparado'])
        self.assertEqual(result['leituras_observadas']['fontes']['postgresql'], 1)
        self.assertFalse(result['postgresql_acessado'])
        self.assertNotIn('PRIVATE', output.getvalue())

    def test_invalid_telemetry_fails_closed_without_querying_sql(self):
        for observed in [None, [], {'superficie': 'vpns', 'fontes': []},
                         {'superficie': 'vpns', 'fontes': {'postgresql': -1, 'cache_local': 0}}]:
            reader.STATUS_PATH.write_text(json.dumps({
                'consultado_em_utc': self.now.isoformat(), 'leituras_observadas': observed,
            }))
            with patch.object(reader, 'fetch_snapshot') as fetch, \
                    patch.object(audit, 'datetime', wraps=datetime) as clock, \
                    patch('sys.stdout', new_callable=io.StringIO) as output:
                clock.now.return_value = self.now
                self.assertEqual(audit.main([]), 0)
                self.assertFalse(json.loads(output.getvalue())['telemetria_disponivel'])
                fetch.assert_not_called()


class VPNPageWiringTest(unittest.TestCase):
    def test_stale_local_cache_does_not_use_sql_or_change_existing_freshness_rule(self):
        sql = MagicMock()
        freshness = MagicMock(return_value=False)
        function = load_function('_fresh_vpn_operational_records', {
            'load_operational_state': lambda: {'groups': {'vpns': {'updated_at': 'legacy-stamp', 'records': [{}]}}},
            'snapshot_is_fresh': freshness, 'fortimanager_vpn_reader': sql,
        })
        self.assertEqual(function(), [])
        freshness.assert_called_once_with('legacy-stamp')
        sql.project_records.assert_not_called()

    def test_fresh_local_records_are_projected_in_one_batch(self):
        records = [{'tunel': 'synthetic', 'status': 'online'}]
        sql = MagicMock()
        sql.project_records.return_value = records
        function = load_function('_fresh_vpn_operational_records', {
            'load_operational_state': lambda: {'groups': {'vpns': {'updated_at': 'legacy-stamp', 'records': records}}},
            'snapshot_is_fresh': lambda stamp: True, 'fortimanager_vpn_reader': sql,
        })
        self.assertEqual(function(), records)
        sql.project_records.assert_called_once_with(records)

    def test_view_still_filters_scope_and_formats_up_down_after_projection(self):
        allowed = {'tunel': 'synthetic', 'status': 'online', 'regional': 'REG_A'}
        denied = {'tunel': 'hidden', 'status': 'offline', 'regional': 'REG_B'}
        filtering = MagicMock(side_effect=lambda rows, groups, **kwargs: rows[:1])
        collect = MagicMock(side_effect=AssertionError('Collector must not run for fresh records'))
        view = load_function('vpn_ipsec', {
            '_fresh_vpn_operational_records': lambda: [dict(allowed), dict(denied)],
            '_collect_and_publish_vpns': collect, 'filter_records': filtering,
            '_current_user_groups': lambda: ['synthetic-group'],
            '_available_regional_codes': lambda: ['REG_A', 'REG_B'],
            '_agrupar_vpns_por_regional': lambda records: {
                'vpns_por_regional': {}, 'regionais': ['REG_A'], 'regionais_com_offline': [],
                'total_regionais': 1, 'regionais_sem_offline': 1,
            },
            'datetime': datetime, 'render_template': lambda template, **values: values,
            'app': types.SimpleNamespace(logger=MagicMock()), 'flash': MagicMock(),
        })
        result = view()
        filtering.assert_called_once()
        self.assertEqual(result['vpn_total'], 1)
        self.assertEqual(result['vpns'][0]['status'], 'up')
        self.assertEqual(result['vpn_online'], 1)
        collect.assert_not_called()

    def test_existing_collect_on_cache_expiry_remains_intact(self):
        collect = MagicMock(return_value={'success': False, 'message': 'synthetic-unavailable'})
        view = load_function('vpn_ipsec', {
            '_fresh_vpn_operational_records': lambda: [], '_collect_and_publish_vpns': collect,
            'flash': MagicMock(), 'render_template': lambda template, **values: values,
            'app': types.SimpleNamespace(logger=MagicMock()),
        })
        self.assertEqual(view(), {'vpns': []})
        collect.assert_called_once_with()

    def test_startup_hook_starts_reader_only_and_isolates_failure(self):
        source = ast.parse((ROOT / 'run_web_service.py').read_text(encoding='utf-8-sig'))
        function = next(node for node in source.body if isinstance(node, ast.FunctionDef) and node.name == 'main')
        block = next(node for node in ast.walk(function) if isinstance(node, ast.Try)
                     and any(isinstance(item, ast.ImportFrom)
                             and item.module == 'services.fortimanager_vpn_reader' for item in node.body))
        compiled = compile(ast.Module(body=[block], type_ignores=[]), 'run_web_service.py', 'exec')
        logger = MagicMock()
        with patch.object(reader, 'start_reader') as start:
            exec(compiled, {'app': types.SimpleNamespace(logger=logger)})
            start.assert_called_once_with(logger)
        with patch.object(reader, 'start_reader', side_effect=RuntimeError('private-value')):
            exec(compiled, {'app': types.SimpleNamespace(logger=logger)})
        self.assertNotIn('private-value', str(logger.warning.call_args_list))


if __name__ == '__main__':
    unittest.main()
