"""Regional detail keeps source priority, scoped identities and separate read counters."""

import ast
from copy import deepcopy
from datetime import datetime, timezone
import io
import json
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

from services import link_reader as reader
from scripts.database import audit_link_reader as audit
from tests.unit import link_reader_test as fixtures
from tests.unit.vpn_manager_only_test import load_function


class LinkRegionalReaderTest(unittest.TestCase):
    setUp = fixtures.LinkReaderTest.setUp
    enable = fixtures.LinkReaderTest.enable
    load = fixtures.LinkReaderTest.load

    def helper(self, canonical, operational=()):
        self.fresh = Mock(return_value=list(operational))
        self.canonical = Mock(return_value=canonical)
        return load_function('_obter_links_detalhe_regional', {
            '_obter_links_internet_exibicao': self.canonical,
            '_fresh_operational_records': self.fresh,
        })

    def test_canonical_auto_list_is_projected_once_without_operational_reload_or_sql(self):
        self.load()
        records = [dict(self.record)]
        original = deepcopy(records)
        helper = self.helper(records)
        with patch.object(reader, 'project_records', wraps=reader.project_records) as project, \
                patch.object(reader, 'fetch_snapshot') as fetch:
            result = helper('REG_A', {'links_internet_auto': records}, audit_surface='detalhe_regional')
        self.assertEqual(result, records)
        self.assertIsNot(result[0], records[0])
        self.assertEqual(records, original)
        self.fresh.assert_not_called()
        fetch.assert_not_called()
        project.assert_called_once_with(records, regional='REG_A', audit_surface='detalhe_regional')
        observed = reader.read_audit_snapshot()
        self.assertEqual(observed['fontes'], {'postgresql': 0, 'cache_local': 0})
        self.assertEqual(observed['por_superficie']['detalhe_regional']['fontes'], {'postgresql': 1, 'cache_local': 0})

    def test_empty_auto_list_does_not_resurrect_operational_links(self):
        helper = self.helper([], [self.record])
        with patch.object(reader, 'project_records') as project:
            self.assertEqual(helper('REG_A', {'links_internet_auto': []}, audit_surface='detalhe_regional'), [])
        self.fresh.assert_not_called()
        project.assert_not_called()

    def test_legacy_without_auto_list_keeps_fresh_operational_priority(self):
        self.load()
        legacy = dict(self.record, id='LEGACY')
        helper = self.helper([legacy], [self.record])
        state = {'snapshot': True}
        result = helper('REG_A', {}, state, ['REG_A'], audit_surface='detalhe_regional')
        self.assertEqual(result, [self.record])
        self.fresh.assert_called_once_with('links', 'REG_A', state=state, available_regionals=['REG_A'])

    def test_legacy_is_preserved_when_operational_records_are_absent(self):
        helper = self.helper([self.record])
        self.assertEqual(helper('REG_A', {}, audit_surface='detalhe_regional'), [self.record])

    def test_existing_consumers_without_explicit_surface_do_not_use_reader(self):
        records = [self.record]
        helper = self.helper(records)
        with patch.object(reader, 'project_records') as project:
            self.assertIs(helper('REG_A', {'links_internet_auto': records}), records)
        project.assert_not_called()

    def test_same_id_other_regional_and_conflicting_embedded_scope_stay_local(self):
        self.load()
        for code, record in [('REG_B', self.record), ('REG_A', dict(self.record, regional='REG_B'))]:
            helper = self.helper([record])
            self.assertEqual(helper(code, {'links_internet_auto': [record]}, audit_surface='detalhe_regional'), [record])
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['detalhe_regional']['fontes'],
                         {'postgresql': 0, 'cache_local': 2})

    def test_newer_sql_is_applied_before_formatting_without_changing_metadata(self):
        self.load()
        record = dict(self.record, status='offline', packet_loss_percent=100,
                      coletado_em='2026-12-08T12:00:00Z', ultima_verificacao='2026-12-08T09:00:00',
                      provedor='manual', velocidade='1 Gbps', papel_link='backup')
        helper = self.helper([record])
        result = helper('REG_A', {'links_internet_auto': [record]}, audit_surface='detalhe_regional')[0]
        self.assertEqual(result['status'], 'online')
        self.assertEqual(result['ultima_verificacao'], '2026-12-08T10:00:00')
        for field in ('provedor', 'velocidade', 'papel_link'):
            self.assertEqual(result[field], record[field])
        self.assertEqual(record['status'], 'offline')

    def test_unconfirmed_protected_newer_local_and_raw_diagnostics_are_preserved(self):
        self.load()
        for changes in ({'coleta_status_confirmada': False, 'coletado_em': None},
                        {'ativo': False}, {'em_manutencao': True},
                        {'coletado_em': '2026-12-08T13:30:00Z'},
                        {'coletado_em': '2026-12-08T12:00:00Z', 'sla_data': {'original': True}}):
            record = dict(self.record, **changes)
            helper = self.helper([record])
            self.assertEqual(helper('REG_A', {'links_internet_auto': [record]}, audit_surface='detalhe_regional'), [record])
        self.assertEqual(reader.read_audit_snapshot()['por_superficie']['detalhe_regional']['fontes']['postgresql'], 0)

    def test_reader_exception_keeps_local_detail_records(self):
        helper = self.helper([self.record])
        with patch.object(reader, 'project_records', side_effect=RuntimeError('PRIVATE')):
            self.assertEqual(helper('REG_A', {'links_internet_auto': [self.record]},
                                    audit_surface='detalhe_regional'), [self.record])

    def test_unknown_surface_is_rejected_before_memory_or_sql(self):
        with patch.object(reader, '_batch_snapshot') as batch:
            with self.assertRaises(ValueError):
                reader.project_records([self.record], audit_surface='PRIVATE')
        batch.assert_not_called()

    def test_audit_exports_separate_sanitized_surface_counts(self):
        self.load()
        reader.project_records([self.record], regional='REG_A', audit_surface='detalhe_regional')
        reader._publish_status('leitura_preparada', 1)
        status = json.loads(self.status.read_text())
        status['consultado_em_utc'] = datetime.now(timezone.utc).isoformat()
        status['leituras_observadas']['por_superficie']['detalhe_regional']['PRIVATE'] = 'SECRET'
        self.status.write_text(json.dumps(status))
        with patch('sys.stdout', new_callable=io.StringIO) as output:
            self.assertEqual(audit.main([]), 0)
        result = json.loads(output.getvalue())
        self.assertEqual(result['leituras_observadas']['por_superficie']['detalhe_regional']['fontes']['postgresql'], 1)
        self.assertNotIn('SECRET', output.getvalue())
        for surfaces in ({'PRIVATE': {}}, {'detalhe_regional': {'fontes': {'postgresql': -1, 'cache_local': 0}}}):
            status['leituras_observadas']['por_superficie'] = surfaces
            self.status.write_text(json.dumps(status))
            with patch('sys.stdout', new_callable=io.StringIO) as output:
                self.assertEqual(audit.main([]), 0)
            self.assertFalse(json.loads(output.getvalue())['telemetria_disponivel'])

    def test_only_detail_route_opts_in_before_template_formatting(self):
        root = Path(__file__).resolve().parents[2]
        tree = ast.parse((root / 'web_config.py').read_text(encoding='utf-8-sig'))
        calls = [(node, call) for node in tree.body if isinstance(node, ast.FunctionDef)
                 for call in ast.walk(node) if isinstance(call, ast.Call)
                 and isinstance(call.func, ast.Name) and call.func.id == '_obter_links_detalhe_regional']
        opted = [(node, call) for node, call in calls if any(key.arg == 'audit_surface' for key in call.keywords)]
        self.assertEqual(len(opted), 1)
        route, call = opted[0]
        self.assertEqual(route.name, 'detalhar_regional')
        self.assertEqual(next(key.value.value for key in call.keywords if key.arg == 'audit_surface'), 'detalhe_regional')
        template_calls = [item for item in ast.walk(route) if isinstance(item, ast.Call)
                          and isinstance(item.func, ast.Name) and item.func.id == '_preparar_link_para_template']
        self.assertLess(call.lineno, min(item.lineno for item in template_calls))


if __name__ == '__main__':
    unittest.main()
