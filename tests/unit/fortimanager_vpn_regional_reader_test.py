"""Regional VPN projection keeps freshness, scope and grouping with existing helpers."""

from copy import deepcopy
from datetime import datetime
import io
import json
import unittest
from unittest.mock import MagicMock, patch

from services import fortimanager_vpn_reader as reader
from scripts.database import audit_fortimanager_vpn_reader as audit
from tests.unit import fortimanager_vpn_reader_test as reader_tests
from tests.unit.vpn_manager_only_test import load_function


class RegionalReaderTest(unittest.TestCase):
    setUp = reader_tests.FortiManagerVPNReaderTest.setUp
    enable = reader_tests.FortiManagerVPNReaderTest.enable
    load = reader_tests.FortiManagerVPNReaderTest.load

    def test_surface_counts_are_separate_and_copies_are_isolated(self):
        self.load()
        original = deepcopy(self.record)
        with patch.object(reader, 'fetch_snapshot') as fetch:
            self.assertEqual(reader.project_records([original], audit_surface='detalhe_regional'), [original])
            reader.project_records([original])
        fetch.assert_not_called()
        observed = reader.read_audit_snapshot()
        self.assertEqual(observed['fontes'], {'postgresql': 1, 'cache_local': 0})
        self.assertEqual(observed['por_superficie']['detalhe_regional']['fontes'], observed['fontes'])
        observed['por_superficie']['detalhe_regional']['fontes']['postgresql'] = 999
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['detalhe_regional']['fontes']['postgresql'], 1)
        self.assertEqual(original, self.record)

    def test_disabled_regional_reader_keeps_local_without_io(self):
        with patch.object(reader, 'enabled') as enabled, patch.object(reader, 'fetch_snapshot') as fetch:
            self.assertEqual(reader.project_records([self.record], audit_surface='detalhe_regional'), [self.record])
        enabled.assert_not_called()
        fetch.assert_not_called()
        observed = reader.read_audit_snapshot()
        self.assertEqual(observed['fontes'], {'postgresql': 0, 'cache_local': 0})
        self.assertEqual(observed['por_superficie']['detalhe_regional']['fontes']['cache_local'], 1)

    def test_unknown_surface_is_rejected_before_io(self):
        with patch.object(reader, '_batch_snapshot') as snapshot:
            with self.assertRaises(ValueError):
                reader.project_records([self.record], audit_surface='PRIVATE')
        snapshot.assert_not_called()

    def test_audit_reads_sanitized_surface_counts_without_sql(self):
        self.load()
        reader.project_records([self.record], audit_surface='detalhe_regional')
        reader._publish_status('leitura_preparada', 2)
        with patch.object(reader, 'fetch_snapshot') as fetch, \
                patch.object(audit, 'datetime', wraps=datetime) as clock, \
                patch('sys.stdout', new_callable=io.StringIO) as output:
            clock.now.return_value = self.now
            self.assertEqual(audit.main([]), 0)
        fetch.assert_not_called()
        result = json.loads(output.getvalue())
        self.assertTrue(result['telemetria_disponivel'])
        self.assertEqual(result['leituras_observadas']['por_superficie']['detalhe_regional']['fontes']['postgresql'], 1)
        self.assertNotIn('PRIVATE', output.getvalue())

    def test_audit_rejects_invalid_surface_payloads(self):
        for surfaces in [[], {'unknown': {}}, {'detalhe_regional': []},
                         {'detalhe_regional': {'fontes': {'postgresql': True, 'cache_local': 0}}}]:
            with self.subTest(surfaces=surfaces), self.assertRaises((ValueError, KeyError, TypeError)):
                audit._audit_surfaces({'por_superficie': surfaces})


class RegionalWiringTest(unittest.TestCase):
    def function(self, records):
        fresh = MagicMock(return_value=records)
        sql = MagicMock()
        sql.project_records.side_effect = lambda rows, **kwargs: [dict(row) for row in rows]
        group = MagicMock(side_effect=lambda rows: {'vpns_por_regional': {
            'REG_A': {'tunels': [row for row in rows if row['regional'] == 'REG_A']},
        }})
        function = load_function('_obter_vpns_detalhe_regional', {
            '_fresh_operational_records': fresh, 'fortimanager_vpn_reader': sql,
            '_agrupar_vpns_por_regional': group,
        })
        return function, fresh, sql, group

    def test_uses_existing_freshness_and_scope_before_one_memory_batch(self):
        records = [{'tunel': 'A', 'regional': 'REG_A'}, {'tunel': 'B', 'regional': 'REG_B'}]
        function, fresh, sql, group = self.function(records)
        state = {'synthetic': True}
        result = function('REG_A', operational_state=state, available_regionals=['REG_A', 'REG_B'])
        fresh.assert_called_once_with('vpns', state=state, available_regionals=['REG_A', 'REG_B'])
        sql.project_records.assert_called_once_with(records, audit_surface='detalhe_regional')
        group.assert_called_once()
        self.assertEqual(result, records[:1])
        result[0]['tunel'] = 'changed'
        self.assertEqual(records[0]['tunel'], 'A')

    def test_stale_empty_or_denied_records_do_not_project_or_collect(self):
        function, fresh, sql, group = self.function([])
        self.assertEqual(function('REG_A'), [])
        fresh.assert_called_once()
        sql.project_records.assert_not_called()
        group.assert_not_called()


if __name__ == '__main__':
    unittest.main()
