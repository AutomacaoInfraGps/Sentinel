"""Exercise scoped VPN consumers without importing web app or starting integrations."""

import ast
from copy import deepcopy
from datetime import datetime, timedelta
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


class StopAtNotificationBuilder(Exception):
    pass


class VPNConsumersReaderTest(unittest.TestCase):
    setUp = reader_tests.FortiManagerVPNReaderTest.setUp
    enable = reader_tests.FortiManagerVPNReaderTest.enable
    load = reader_tests.FortiManagerVPNReaderTest.load

    def notification_records(self, records, *, fresh=True, sql=reader):
        original = deepcopy(records)
        state = {'groups': {'vpns': {'records': records, 'updated_at': 'fresh' if fresh else 'stale'}}}
        filtering = MagicMock(side_effect=lambda rows, groups, **kwargs: [
            row for row in rows if row.get('regional') == 'REG_A'
        ])
        builder = MagicMock(side_effect=StopAtNotificationBuilder)
        orphan_names = MagicMock(return_value=set())
        function = load_function('_notification_payload', {
            'load_operational_state': lambda: state,
            'snapshot_is_fresh': lambda stamp: stamp == 'fresh',
            '_current_user_groups': lambda: ['synthetic'],
            '_available_regional_codes': lambda: ['REG_A', 'REG_B'],
            'filter_records': filtering,
            '_reconcile_notification_servers': lambda rows: rows,
            'fortimanager_vpn_reader': sql,
            'can_operate_sentinel': lambda groups: False,
            'build_notifications': builder,
            '_notification_orphan_vpn_names': orphan_names,
        })
        with self.assertRaises(StopAtNotificationBuilder):
            function()
        self.assertEqual(records, original)
        self.assertEqual(filtering.call_count, 7)
        for call in filtering.call_args_list:
            self.assertEqual(call.args[1], ['synthetic'])
            self.assertEqual(call.kwargs, {'available_regionals': ['REG_A', 'REG_B']})
        values = builder.call_args.args[0]
        orphan_names.assert_called_once_with(values['vpns'])
        return values['vpns']

    def regional_records(self, records, *, fresh=True):
        state = {'groups': {'vpns': {'records': records, 'updated_at': 'stamp'}}}
        filtering = MagicMock(side_effect=lambda rows, groups, **kwargs: [
            row for row in rows if row.get('regional') == 'REG_A'
        ])
        fresh_records = load_function('_fresh_operational_records', {
            'load_operational_state': MagicMock(side_effect=AssertionError('Use supplied snapshot')),
            'snapshot_is_fresh': lambda stamp: fresh,
            'has_request_context': lambda: True,
            'current_user': types.SimpleNamespace(is_authenticated=True),
            'filter_records': filtering,
            '_current_user_groups': lambda: ['synthetic'],
        })
        module = ast.parse((ROOT / 'web_config.py').read_text(encoding='utf-8-sig'))
        function = next(item for item in module.body if isinstance(item, ast.FunctionDef)
                        and item.name == 'listar_regionais')
        assignment = next(item for item in ast.walk(function) if isinstance(item, ast.Assign)
                          and any(isinstance(target, ast.Name) and target.id == 'vpns_agrupadas'
                                  for target in item.targets))
        grouped = MagicMock(return_value={'vpns_por_regional': {'REG_A': {'tunels': records}}})
        namespace = {
            '_fresh_operational_records': fresh_records,
            'fortimanager_vpn_reader': reader,
            'operational_state': state, 'available_regionals': ['REG_A', 'REG_B'],
            '_agrupar_vpns_por_regional': grouped,
        }
        exec(compile(ast.Module(body=[assignment], type_ignores=[]), 'web_config.py', 'exec'), namespace)
        return grouped.call_args.args[0], filtering

    def test_notifications_project_only_authorized_records_without_sql(self):
        self.load()
        denied = dict(self.record, regional='REG_B', tunel='PRIVATE')
        with patch.object(reader, 'fetch_snapshot') as fetch:
            records = self.notification_records([self.record, denied])
        fetch.assert_not_called()
        self.assertEqual(records, [self.record])
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['notificacoes']['fontes'],
                         {'postgresql': 1, 'cache_local': 0})

    def test_stale_notifications_keep_existing_local_records_and_skip_reader(self):
        sql = MagicMock()
        self.assertEqual(self.notification_records([self.record], fresh=False, sql=sql), [self.record])
        sql.project_records.assert_not_called()

    def test_denied_notifications_do_not_consult_reader_snapshot(self):
        self.load()
        with patch.object(reader, '_batch_snapshot') as snapshot:
            self.assertEqual(self.notification_records([dict(self.record, regional='REG_B')]), [])
        snapshot.assert_not_called()

    def test_notifications_use_newer_sql_evidence_before_existing_alert_builder(self):
        self.load()
        older = dict(self.record, coletado_em=(self.now - timedelta(hours=1)).isoformat(), status='offline')
        self.assertEqual(self.notification_records([older]), [self.record])

    def test_notifications_preserve_newer_local_and_protected_status(self):
        self.load()
        for record in [dict(self.record, coletado_em=self.now.isoformat(), status='offline'),
                       dict(self.record, status='maintenance'), dict(self.record, ativo=False)]:
            with self.subTest(record=record):
                self.assertEqual(self.notification_records([record]), [record])

    def test_disabled_notifications_keep_data_without_config_or_sql_io(self):
        with patch.object(reader, 'enabled') as enabled, patch.object(reader, 'fetch_snapshot') as fetch:
            self.assertEqual(self.notification_records([self.record]), [self.record])
        enabled.assert_not_called()
        fetch.assert_not_called()

    def test_regionals_use_existing_scope_and_one_projection_batch(self):
        self.load()
        records = [self.record, dict(self.record, regional='REG_B', tunel='PRIVATE')]
        with patch.object(reader, 'fetch_snapshot') as fetch, \
                patch.object(reader, 'enabled', return_value=True) as enabled:
            projected, filtering = self.regional_records(records)
        self.assertEqual(projected, [self.record])
        enabled.assert_called_once_with()
        fetch.assert_not_called()
        filtering.assert_called_once()
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['regionais']['fontes'],
                         {'postgresql': 1, 'cache_local': 0})

    def test_stale_or_denied_regionals_do_not_consult_reader_snapshot(self):
        self.load()
        with patch.object(reader, '_batch_snapshot') as snapshot:
            self.assertEqual(self.regional_records([self.record], fresh=False)[0], [])
            self.assertEqual(self.regional_records([dict(self.record, regional='REG_B')])[0], [])
        snapshot.assert_not_called()

    def test_disabled_regionals_keep_records_without_io(self):
        with patch.object(reader, 'enabled') as enabled, patch.object(reader, 'fetch_snapshot') as fetch:
            self.assertEqual(self.regional_records([self.record])[0], [self.record])
        enabled.assert_not_called()
        fetch.assert_not_called()

    def test_surface_audit_preserves_existing_counters_and_exports_no_identity(self):
        self.load()
        self.notification_records([self.record])
        self.regional_records([self.record])
        reader._publish_status('leitura_preparada', 2)
        with patch.object(audit, 'datetime', wraps=datetime) as clock, \
                patch('sys.stdout', new_callable=io.StringIO) as output:
            clock.now.return_value = self.now
            self.assertEqual(audit.main([]), 0)
        result = json.loads(output.getvalue())
        observed = result['leituras_observadas']
        self.assertTrue(result['telemetria_disponivel'])
        self.assertEqual(observed['fontes'], {'postgresql': 0, 'cache_local': 0})
        self.assertEqual(observed['por_superficie']['regionais']['fontes']['postgresql'], 1)
        self.assertEqual(observed['por_superficie']['notificacoes']['fontes']['postgresql'], 1)
        self.assertFalse(result['postgresql_acessado'])
        for field in reader.IDENTITY_FIELDS:
            self.assertNotIn(field, output.getvalue())


if __name__ == '__main__':
    unittest.main()
